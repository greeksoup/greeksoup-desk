"""Upstox (India). An API key and secret from the Upstox developer console
(free for its clients), and a login every trading day: the reader logs in on
Upstox's page, the redirect carries a code, and the desk exchanges it for the
day's access token. Upstox issues no refresh token and every token dies at
3:30 AM the next morning, so the login is a daily one. Reads /v2/user/profile,
/v2/portfolio/long-term-holdings and /v2/user/get-funds-and-margin. Holdings
come priced, so the desk does not mark them from Yahoo. Source:
upstox.com/developer/api-documentation."""

import os

import requests

from brokers import BrokerError, derive, instruments, num, pace, quote_result, quote_row, quotes_off, tape_names

META = {
    "label": "Upstox",
    "where": "India",
    "region": "in",
    "daily_login": True,
    "docs": "https://upstox.com/developer/api-documentation/",
    "how": "The Upstox developer console: create an app, set its redirect address to this desk's Settings address, and copy the API key and secret. Then log in once each trading day from this screen.",
    "fields": [
        {"env": "UPSTOX_API_KEY", "label": "API key", "secret": True},
        {"env": "UPSTOX_API_SECRET", "label": "API secret", "secret": True},
        {"env": "UPSTOX_REDIRECT_URI", "label": "Redirect address", "required": False,
         "hint": "the address you registered on the app; empty means this desk's Settings address"},
    ],
    "token_hint": "After the login the page jumps to your redirect address with code= in it; paste that value, or the whole address. The code is single use and lasts a few minutes.",
    "token_param": "code",
}

BASE = "https://api.upstox.com/v2"


def _redirect(cfg):
    got = (cfg.get("UPSTOX_REDIRECT_URI") or "").strip()
    return got or f"http://localhost:{os.getenv('DESK_PORT', '8765')}/settings"


def login_url(cfg):
    from urllib.parse import urlencode
    q = urlencode({"response_type": "code", "client_id": cfg["UPSTOX_API_KEY"],
                   "redirect_uri": _redirect(cfg)})
    return f"{BASE}/login/authorization/dialog?{q}"


def exchange_token(cfg, code):
    try:
        r = requests.post(BASE + "/login/authorization/token",
                          headers={"Accept": "application/json",
                                   "Content-Type": "application/x-www-form-urlencoded"},
                          data={"code": code, "client_id": cfg["UPSTOX_API_KEY"],
                                "client_secret": cfg["UPSTOX_API_SECRET"],
                                "redirect_uri": _redirect(cfg),
                                "grant_type": "authorization_code"},
                          timeout=20)
    except requests.RequestException as exc:
        raise BrokerError("Could not reach Upstox: " + str(exc)[:120]) from exc
    j = r.json() if r.content else {}
    tok = j.get("access_token")
    if r.status_code != 200 or not tok:
        msg = ((j.get("errors") or [{}])[0].get("message") if isinstance(j.get("errors"), list) else None)
        raise BrokerError("Upstox did not accept that login: " + str(msg or j.get("message") or r.status_code)[:160]
                          + " The code is single use, so log in again for a fresh one.")
    return tok


def _get(client, path, **params):
    try:
        r = requests.get(BASE + path, headers=client["headers"], params=params, timeout=20)
    except requests.RequestException as exc:
        raise BrokerError("Could not reach Upstox: " + str(exc)[:120]) from exc
    j = r.json() if r.content else {}
    if r.status_code in (401, 403):
        raise BrokerError("Upstox's session for today is not valid. Every token dies at 3:30 AM, so log in again from this screen.")
    if r.status_code != 200 or j.get("status") != "success":
        errs = j.get("errors") if isinstance(j.get("errors"), list) else []
        msg = errs[0].get("message") if errs else j.get("message")
        raise BrokerError("Upstox answered: " + str(msg or r.status_code)[:160])
    return j.get("data")


def connect(cfg, token=None):
    if not token:
        return None
    client = {"headers": {"Accept": "application/json", "Authorization": "Bearer " + token}}
    client["profile"] = _get(client, "/user/profile") or {}
    return client


def label(client):
    uid = str((client.get("profile") or {}).get("user_id") or "")
    return f"A/C ··{uid[-4:]}" if len(uid) >= 4 else "account"


def equity(client):
    rows = []
    for h in _get(client, "/portfolio/long-term-holdings") or []:
        exch = (h.get("exchange") or "NSE").upper()
        sym = h.get("trading_symbol") or h.get("tradingsymbol") or ""
        rows.append(derive({
            "code": sym, "name": h.get("company_name") or "", "exch": exch,
            "qty": num(h.get("quantity")), "avg": num(h.get("average_price")),
            "ltp": num(h.get("last_price")), "value": None,
            "pnl": num(h.get("pnl")), "pnl_pct": None,
            "day_pct": num(h.get("day_change_percentage")),
            "currency": "INR", "ysym": sym + (".BO" if exch.startswith("BSE") else ".NS"),
        }))
    return rows


def funds(client):
    # Since 19 July 2025 Upstox returns both segments combined in the equity block.
    d = _get(client, "/user/get-funds-and-margin") or {}
    eq = d.get("equity") or d.get("commodity") or {}
    return {"cash": num(eq.get("available_margin")), "currency": "INR",
            "buying_power": num(eq.get("available_margin"))}


def quote(client, code, exch="NSE"):
    """A live price with the order book, from GET /v2/market-quote/quotes, which Upstox
    serves free ("All trading + data APIs are free of cost"). Upstox names a stock by its
    ISIN (NSE_EQ|INE002A01018), which the shared instrument list supplies. The previous
    close is last price less net_change, "the absolute change from yesterday's close"."""
    if quotes_off(client):
        return None
    exch = (exch or "NSE").upper()
    inst = instruments.lookup(code, exch)
    if not inst or not inst["isin"]:
        return None
    pace("upstox-quote", 0.1)
    try:
        r = requests.get(BASE + "/market-quote/quotes", headers=client["headers"],
                         params={"instrument_key": f"{exch}_EQ|{inst['isin']}"}, timeout=10)
        j = r.json() if r.content else {}
    except (requests.RequestException, ValueError):
        return None
    if r.status_code in (401, 403):
        return None
    if r.status_code != 200 or j.get("status") != "success":
        return quote_result(client, None)
    data = j.get("data") or {}
    q = data.get(f"{exch}_EQ:{str(code).upper()}") or (next(iter(data.values())) if data else {})
    ltp, chg = num(q.get("last_price")), num(q.get("net_change"))
    o = q.get("ohlc") or {}
    return quote_result(client, quote_row(code, exch, ltp, (ltp - chg) if (ltp and chg is not None) else None,
                                          o.get("open"), o.get("high"), o.get("low"),
                                          q.get("depth"), q.get("volume")))


# ---- the options tape on Desk · Home ---------------------------------------------
# The tape list keeps ICICI-style codes (data/fno_watchlist.json); Upstox names an index by
# its own key. A stock option is asked by the stock's ISIN, as quote() does.
INDEX_KEYS = {
    "NIFTY": "NSE_INDEX|Nifty 50", "NIFTY50": "NSE_INDEX|Nifty 50",
    "CNXBAN": "NSE_INDEX|Nifty Bank", "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "NIFFIN": "NSE_INDEX|Nifty Fin Service", "FINNIFTY": "NSE_INDEX|Nifty Fin Service",
    "NIFSEL": "NSE_INDEX|NIFTY MID SELECT", "MIDCPNIFTY": "NSE_INDEX|NIFTY MID SELECT",
    "BSESEN": "BSE_INDEX|SENSEX", "SENSEX": "BSE_INDEX|SENSEX",
}


def _underlying_key(code):
    c = str(code or "").upper()
    if c in INDEX_KEYS:
        return INDEX_KEYS[c]
    inst = instruments.lookup(c, "NSE")
    return f"NSE_EQ|{inst['isin']}" if inst and inst.get("isin") else None


def _breeze_rows(side, strike, spot):
    """One side of an Upstox chain row in the shape fno.analyze reads (the Breeze chain's keys)."""
    md = (side or {}).get("market_data") or {}
    oi, prev = num(md.get("oi")), num(md.get("prev_oi"))
    return {"strike_price": strike, "spot_price": spot, "ltp": md.get("ltp"),
            "open_interest": oi, "chnge_oi": (oi - prev) if (oi is not None and prev is not None) else None,
            "volume": md.get("volume"), "iv": ((side or {}).get("option_greeks") or {}).get("iv")}


def tape(client):
    """Put/call, walls, the day's fresh open interest, expected move and skew for each name on
    the tape list, live through the reader's own Upstox login. GET /v2/option/contract gives the
    expiries; GET /v2/option/chain returns, per strike, the call and the put with last price,
    volume, open interest and yesterday's, bid and ask, and the greeks with implied volatility.
    Upstox serves its data APIs free to its clients. The nearest expiry is read."""
    from datetime import date
    from fno import analyze
    out = []
    for code, _exch in tape_names():
        key = _underlying_key(code)
        if not key:
            out.append({"code": code, "error": "not an Upstox underlying"})
            continue
        try:
            pace("upstox-chain", 0.25)
            contracts = _get(client, "/option/contract", instrument_key=key) or []
            today = date.today().isoformat()
            expiries = sorted({c.get("expiry") for c in contracts if (c.get("expiry") or "") >= today})
            if not expiries:
                out.append({"code": code, "error": "no chain"})
                continue
            pace("upstox-chain", 0.25)
            rows = _get(client, "/option/chain", instrument_key=key, expiry_date=expiries[0]) or []
        except BrokerError as exc:
            out.append({"code": code, "error": str(exc)[:120]})
            continue
        calls, puts = [], []
        for r in rows:
            k, sp = num(r.get("strike_price")), num(r.get("underlying_spot_price"))
            if k is None:
                continue
            calls.append(_breeze_rows(r.get("call_options"), k, sp))
            puts.append(_breeze_rows(r.get("put_options"), k, sp))
        if not calls:
            out.append({"code": code, "error": "no chain"})
            continue
        m = analyze(calls, puts)
        out.append({
            "code": code, "expiry": expiries[0], "spot": m["spot"],
            "pcr": m["pcr_oi"], "flow_pcr": m["flow_pcr"],
            "support": m["support"][0] if m["support"] else None,
            "resistance": m["resistance"][0] if m["resistance"] else None,
            "exp_move_pct": m["exp_move_pct"], "skew": m["skew"],
        })
    return out
