"""Zerodha, through Kite Connect (India). An app key and secret from
developers.kite.trade (Zerodha charges for a Kite Connect app), and a login
every trading day: the reader logs in on Zerodha's page, the redirect carries a
request_token, and the desk exchanges it for the day's access token
(sha256 of key + request_token + secret). The token dies at 6 AM the next day.
Reads /user/profile, /portfolio/holdings and /user/margins. On the paid plan,
the options tape on Desk · Home comes from the NFO instrument list and /quote.
Source: kite.trade/docs/connect/v3."""

import csv
import gzip
import hashlib
import io

import requests

from brokers import (BrokerError, chain_side, derive, fno_name, num, pace, quote_result, quote_row, quotes_off,
                     quotes_refused, tape_names, tape_summary)

META = {
    "label": "Zerodha (Kite Connect)",
    "where": "India",
    "region": "in",
    "daily_login": True,
    "docs": "https://kite.trade/docs/connect/v3/",
    "how": "developers.kite.trade: create a Kite Connect app (Zerodha charges for it), set its redirect address to this desk's Settings address, and copy the API key and secret. Then log in once each trading day from this screen.",
    "fields": [
        {"env": "KITE_API_KEY", "label": "API key", "secret": True},
        {"env": "KITE_API_SECRET", "label": "API secret", "secret": True},
    ],
    "token_hint": "After the login the page jumps to your redirect address with request_token= in it; paste that value, or the whole address.",
    "token_param": "request_token",
}

BASE = "https://api.kite.trade"


def login_url(cfg):
    return f"https://kite.zerodha.com/connect/login?v=3&api_key={cfg['KITE_API_KEY']}"


def exchange_token(cfg, request_token):
    checksum = hashlib.sha256((cfg["KITE_API_KEY"] + request_token + cfg["KITE_API_SECRET"]).encode()).hexdigest()
    try:
        r = requests.post(BASE + "/session/token", headers={"X-Kite-Version": "3"},
                          data={"api_key": cfg["KITE_API_KEY"], "request_token": request_token, "checksum": checksum},
                          timeout=20)
    except requests.RequestException as exc:
        raise BrokerError("Could not reach Zerodha: " + str(exc)[:120]) from exc
    j = r.json() if r.content else {}
    if r.status_code != 200 or j.get("status") != "success":
        raise BrokerError("Zerodha did not accept that login: " + str(j.get("message") or r.status_code)[:160])
    return j["data"]["access_token"]


def _get(client, path):
    r = requests.get(BASE + path, headers=client["headers"], timeout=20)
    j = r.json() if r.content else {}
    if r.status_code in (401, 403) or j.get("error_type") == "TokenException":
        raise BrokerError("Zerodha's session for today is not valid. Log in again from this screen.")
    if r.status_code != 200 or j.get("status") != "success":
        raise BrokerError("Zerodha answered: " + str(j.get("message") or r.status_code)[:160])
    return j.get("data")


def connect(cfg, token=None):
    if not token:
        return None
    client = {"headers": {"X-Kite-Version": "3", "Authorization": f"token {cfg['KITE_API_KEY']}:{token}"}}
    client["profile"] = _get(client, "/user/profile") or {}
    return client


def label(client):
    uid = str((client.get("profile") or {}).get("user_id") or "")
    return f"A/C ··{uid[-4:]}" if len(uid) >= 4 else "account"


def equity(client):
    rows = []
    for h in _get(client, "/portfolio/holdings") or []:
        qty = (num(h.get("quantity")) or 0) + (num(h.get("t1_quantity")) or 0)
        exch = h.get("exchange") or "NSE"
        sym = h.get("tradingsymbol") or ""
        rows.append(derive({
            "code": sym, "name": "", "exch": exch, "qty": qty,
            "avg": num(h.get("average_price")), "ltp": num(h.get("last_price")),
            "value": None, "pnl": num(h.get("pnl")), "pnl_pct": None,
            "day_pct": num(h.get("day_change_percentage")),
            "currency": "INR", "ysym": sym + (".BO" if exch == "BSE" else ".NS"),
        }))
    return rows


def funds(client):
    m = _get(client, "/user/margins") or {}
    eq = m.get("equity") or {}
    avail = eq.get("available") or {}
    return {"cash": num(avail.get("cash")), "currency": "INR",
            "buying_power": num(avail.get("live_balance")), "equity": num(eq.get("net"))}


def quote(client, code, exch="NSE"):
    """A live price with the order book, from GET /quote?i=NSE:SYMBOL, which Kite Connect
    serves on the paid plan (₹500 a month per app key); the free Personal plan "does not
    include live market data". A refusal switches prices off for the session and the desk
    uses the free feed. Kite allows one quote call a second."""
    if quotes_off(client):
        return None
    exch = (exch or "NSE").upper()
    key = f"{exch}:{str(code).upper()}"
    pace("kite-quote", 1.05)
    try:
        r = requests.get(BASE + "/quote", headers=client["headers"], params={"i": key}, timeout=10)
        j = r.json() if r.content else {}
    except (requests.RequestException, ValueError):
        return None
    if r.status_code == 403 and j.get("error_type") != "TokenException":
        return quotes_refused(client)
    if r.status_code != 200 or j.get("status") != "success":
        return quote_result(client, None) if r.status_code != 403 else None
    q = (j.get("data") or {}).get(key) or {}
    o = q.get("ohlc") or {}
    return quote_result(client, quote_row(code, exch, q.get("last_price"), o.get("close"),
                                          o.get("open"), o.get("high"), o.get("low"),
                                          q.get("depth"), q.get("volume")))


# Kite names an index by its exchange name; the tape list uses the options name.
INDEX_QUOTE = {"NIFTY": "NSE:NIFTY 50", "BANKNIFTY": "NSE:NIFTY BANK",
               "FINNIFTY": "NSE:NIFTY FIN SERVICE", "MIDCPNIFTY": "NSE:NIFTY MID SELECT"}


def _nfo_options(client):
    """{name: [(tradingsymbol, expiry, "C"|"P", strike)]} from GET /instruments/NFO, Kite's
    gzipped CSV of the day's derivatives, read once a day per session."""
    from datetime import date
    day = date.today().isoformat()
    if client.get("nfo_day") == day:
        return client["nfo"]
    pace("kite-quote", 1.05)
    try:
        r = requests.get(BASE + "/instruments/NFO", headers=client["headers"], timeout=60)
    except requests.RequestException as exc:
        raise BrokerError("Could not reach Zerodha: " + str(exc)[:120]) from exc
    if r.status_code != 200:
        raise BrokerError(f"Zerodha answered {r.status_code} for the instrument list.")
    raw = r.content
    text = (gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw).decode("utf-8", "replace")
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        kind = row.get("instrument_type")
        if kind in ("CE", "PE") and row.get("expiry"):
            out.setdefault(str(row.get("name") or "").upper(), []).append(
                (row["tradingsymbol"], row["expiry"][:10], kind[0], num(row.get("strike"))))
    client["nfo"], client["nfo_day"] = out, day
    return out


def _quotes(client, keys):
    """GET /quote for up to 500 instruments. A refusal that is not about the session means the
    app is on the free Personal plan, which carries no market data."""
    pace("kite-quote", 1.05)
    try:
        r = requests.get(BASE + "/quote", headers=client["headers"], params=[("i", k) for k in keys], timeout=20)
        j = r.json() if r.content else {}
    except (requests.RequestException, ValueError) as exc:
        raise BrokerError("Could not reach Zerodha: " + str(exc)[:120]) from exc
    if r.status_code == 403 and j.get("error_type") != "TokenException":
        raise BrokerError("Zerodha's market data needs the paid Kite Connect plan.")
    if r.status_code != 200 or j.get("status") != "success":
        raise BrokerError("Zerodha answered: " + str(j.get("message") or r.status_code)[:160])
    return j.get("data") or {}


def tape(client):
    """Put/call, walls, expected move and skew for each name on the tape list, from Kite's own
    NFO instrument list and /quote (last price, volume and open interest per contract; the paid
    plan). The nearest expiry is read: the share or index price first, then up to 249 strikes
    nearest it in one quote call. Kite gives no previous open interest or implied volatility,
    so the day's fresh positions stay empty; the skew here is a price ratio and needs neither."""
    from datetime import date
    out = []
    today = date.today().isoformat()
    for code, _exch in tape_names():
        name = fno_name(code)
        try:
            listed = [o for o in _nfo_options(client).get(name, []) if o[1] >= today and o[3] is not None]
            if not listed:
                out.append({"code": code, "error": "no NSE options for this name"})
                continue
            exp = min(o[1] for o in listed)
            listed = [o for o in listed if o[1] == exp]
            ukey = INDEX_QUOTE.get(name, "NSE:" + name)
            spot = num((_quotes(client, [ukey]).get(ukey) or {}).get("last_price"))
            strikes = sorted({o[3] for o in listed})
            mid = spot if spot else strikes[len(strikes) // 2]
            keep = set(sorted(strikes, key=lambda k: abs(k - mid))[:249])
            picked = [o for o in listed if o[3] in keep]
            got = _quotes(client, ["NFO:" + o[0] for o in picked])
        except BrokerError as exc:
            out.append({"code": code, "error": str(exc)[:120]})
            continue
        calls, puts = [], []
        for sym, _e, cp, strike in picked:
            q = got.get("NFO:" + sym)
            if q:
                side = chain_side(strike, spot, q.get("last_price"), q.get("oi"), None, q.get("volume"))
                (calls if cp == "C" else puts).append(side)
        out.append(tape_summary(code, exp, calls, puts))
    return out
