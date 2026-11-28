"""Dhan (India), through DhanHQ v2. Free for its clients. The reader generates
an access token in My Profile on web.dhan.co and pastes it here; it lasts 24
hours from the moment it is made. An account with TOTP switched on can give the
PIN and the authenticator secret instead, and the desk makes its own token each
time it connects. Reads /v2/profile, /v2/holdings and /v2/fundlimit. Dhan
prices holdings only for accounts on its data plan, so this file returns the
cost side and the desk marks every line from Yahoo. On the same data plan,
POST /v2/optionchain fills the options tape on Desk · Home. Source:
dhanhq.co/docs/v2.

Nothing in this file places a trade."""

import requests

from brokers import (BrokerError, chain_side, derive, fno_name, instruments, num, pace, quote_result, quote_row,
                     quotes_off, quotes_refused, tape_names, tape_summary, totp_now)

META = {
    "label": "Dhan",
    "where": "India",
    "region": "in",
    "daily_login": False,
    "docs": "https://dhanhq.co/docs/v2/",
    "how": "web.dhan.co, My Profile, Access DhanHQ APIs: generate a token and paste it below with your client id. The token lasts 24 hours. To stop pasting, switch TOTP on for the account and fill the last two boxes instead; the desk then makes its own token.",
    "fields": [
        {"env": "DHAN_CLIENT_ID", "label": "Client id"},
        {"env": "DHAN_ACCESS_TOKEN", "label": "Access token", "secret": True, "required": False,
         "hint": "from My Profile on web.dhan.co; leave empty if you fill the two boxes below"},
        {"env": "DHAN_PIN", "label": "Trading PIN", "secret": True, "required": False,
         "hint": "only for the automatic login"},
        {"env": "DHAN_TOTP_SECRET", "label": "Authenticator secret", "secret": True, "required": False,
         "hint": "the letters behind the TOTP QR code, not the six digits"},
    ],
}

BASE = "https://api.dhan.co/v2"
AUTH = "https://auth.dhan.co/app/generateAccessToken"


def _get(client, path):
    try:
        r = requests.get(BASE + path, headers=client["headers"], timeout=20)
    except requests.RequestException as exc:
        raise BrokerError("Could not reach Dhan: " + str(exc)[:120]) from exc
    if r.status_code in (401, 403):
        raise BrokerError("Dhan did not accept this token. It lasts 24 hours, so make a fresh one in My Profile on web.dhan.co and save it here.")
    if r.status_code == 404:          # DhanHQ answers 404 for an empty book
        return []
    if r.status_code != 200:
        body = (r.text or "")[:160]
        raise BrokerError(f"Dhan answered {r.status_code} for {path}. {body}".strip())
    return r.json() if r.content else []


def _mint(cfg):
    """A token of our own, for an account with TOTP on. Returns None when Dhan will not."""
    try:
        r = requests.get(AUTH, params={"dhanClientId": cfg["DHAN_CLIENT_ID"],
                                       "pin": cfg["DHAN_PIN"],
                                       "totp": totp_now(cfg["DHAN_TOTP_SECRET"], "Dhan")},
                         timeout=20)
    except requests.RequestException:
        return None
    if r.status_code != 200:
        return None
    j = r.json() if r.content else {}
    data = j.get("data") if isinstance(j.get("data"), dict) else j
    for key in ("accessToken", "access_token", "token", "jwt"):
        if data.get(key):
            return str(data[key])
    return None


def connect(cfg, token=None):
    tok = ""
    if cfg.get("DHAN_PIN") and cfg.get("DHAN_TOTP_SECRET"):
        tok = _mint(cfg) or ""
    tok = tok or (cfg.get("DHAN_ACCESS_TOKEN") or "").strip()
    if not tok:
        raise BrokerError("Dhan has no token to use. Paste one from My Profile on web.dhan.co, or fill the PIN and the authenticator secret so the desk can make its own.")
    client = {"headers": {"Accept": "application/json", "Content-Type": "application/json",
                          "access-token": tok, "client-id": cfg["DHAN_CLIENT_ID"]}}
    prof = _get(client, "/profile")
    client["profile"] = prof if isinstance(prof, dict) else {}
    return client


def label(client):
    cid = str((client.get("profile") or {}).get("dhanClientId") or client["headers"].get("client-id") or "")
    return f"A/C ··{cid[-4:]}" if len(cid) >= 4 else "account"


def equity(client):
    d = _get(client, "/holdings")
    rows = []
    for h in d if isinstance(d, list) else []:
        exch = (h.get("exchange") or "NSE").upper()
        sym = h.get("tradingSymbol") or ""
        rows.append(derive({
            "code": sym, "name": "", "exch": exch,
            "qty": num(h.get("totalQty")), "avg": num(h.get("avgCostPrice")),
            "ltp": None, "value": None, "pnl": None, "pnl_pct": None, "day_pct": None,
            "currency": "INR", "ysym": sym + (".BO" if exch.startswith("BSE") else ".NS"),
        }))
    return rows


def funds(client):
    d = _get(client, "/fundlimit")
    d = d if isinstance(d, dict) else {}
    # Dhan's own spelling of the balance field is availabelBalance.
    cash = num(d.get("availabelBalance"))
    if cash is None:
        cash = num(d.get("availableBalance"))
    return {"cash": cash, "currency": "INR",
            "buying_power": num(d.get("withdrawableBalance")) or cash}


def quote(client, code, exch="NSE"):
    """A live price with the order book, from POST /v2/marketfeed/quote. Dhan charges for
    its Data APIs (₹499 a month); without them it answers DH-902, "User has not subscribed
    to Data APIs", and the desk switches prices off for the session and uses the free feed.
    Dhan names a stock by the exchange's number for it, which the shared instrument list
    supplies. One quote call a second."""
    if quotes_off(client):
        return None
    exch = (exch or "NSE").upper()
    inst = instruments.lookup(code, exch)
    if not inst or not inst["token"]:
        return None
    seg = f"{exch}_EQ"
    pace("dhan-quote", 1.05)
    try:
        r = requests.post(BASE + "/marketfeed/quote", headers=client["headers"],
                          json={seg: [int(inst["token"])]}, timeout=10)
        j = r.json() if r.content else {}
    except (requests.RequestException, ValueError):
        return None
    err = str(j.get("errorCode") or (j.get("data") or {}).get("errorCode") or "") if isinstance(j, dict) else ""
    if err == "DH-902":
        return quotes_refused(client)
    if r.status_code in (401, 403) or err == "DH-901":
        return None
    if r.status_code != 200:
        return quote_result(client, None)
    q = (((j.get("data") or {}).get(seg) or {}).get(str(inst["token"]))) or {}
    ltp, chg = num(q.get("last_price")), num(q.get("net_change"))
    o = q.get("ohlc") or {}
    return quote_result(client, quote_row(code, exch, ltp, (ltp - chg) if (ltp and chg is not None) else None,
                                          o.get("open"), o.get("high"), o.get("low"),
                                          q.get("depth"), q.get("volume")))


# Dhan's own numbers for the index underlyings (its instrument list, segment I, read 2026-11-29).
# A stock underlying is the exchange's number for the share, which the shared list supplies.
INDEX_IDS = {"NIFTY": 13, "BANKNIFTY": 25, "FINNIFTY": 27, "MIDCPNIFTY": 442, "SENSEX": 51}


class NoDataPlan(Exception):
    pass


def _chain_post(client, path, body):
    """POST to the option chain routes. Dhan allows one unique chain request every three seconds."""
    pace("dhan-chain", 3.1)
    try:
        r = requests.post(BASE + path, headers=client["headers"], json=body, timeout=20)
        j = r.json() if r.content else {}
    except (requests.RequestException, ValueError) as exc:
        raise BrokerError("Could not reach Dhan: " + str(exc)[:120]) from exc
    inner = j.get("data") if isinstance(j, dict) else None
    err = str((j.get("errorCode") if isinstance(j, dict) else "")
              or (inner.get("errorCode") if isinstance(inner, dict) else "") or "")
    if err == "DH-902":
        raise NoDataPlan()
    if r.status_code in (401, 403) or err == "DH-901":
        raise BrokerError("Dhan did not accept this token. It lasts 24 hours, so make a fresh one in My Profile on web.dhan.co.")
    if r.status_code != 200:
        raise BrokerError(f"Dhan answered {r.status_code} for {path}.")
    return (j or {}).get("data")


def tape(client):
    """Put/call, walls, the day's fresh open interest, expected move and skew for each name on
    the tape list, from Dhan's option chain: per strike, the call and the put with last price,
    open interest and yesterday's, volume and implied volatility. It sits in Dhan's Data API
    plan (₹499 a month); without it Dhan answers DH-902 and every row says so. The nearest
    expiry is read; two requests a name at Dhan's three-second pace."""
    from datetime import date
    out = []
    for code, _exch in tape_names():
        name = fno_name(code)
        if name in INDEX_IDS:
            scrip, seg = INDEX_IDS[name], "IDX_I"
        else:
            inst = instruments.lookup(name, "NSE")
            if not inst or not inst["token"]:
                out.append({"code": code, "error": "not a Dhan underlying"})
                continue
            scrip, seg = int(inst["token"]), "NSE_EQ"
        try:
            today = date.today().isoformat()
            exps = sorted(e for e in (_chain_post(client, "/optionchain/expirylist",
                                                  {"UnderlyingScrip": scrip, "UnderlyingSeg": seg}) or [])
                          if str(e) >= today)
            if not exps:
                out.append({"code": code, "error": "no chain"})
                continue
            data = _chain_post(client, "/optionchain",
                               {"UnderlyingScrip": scrip, "UnderlyingSeg": seg, "Expiry": exps[0]}) or {}
        except NoDataPlan:
            return out + [{"code": c, "error": "Dhan's option chain needs its Data API plan"}
                          for c, _ in tape_names()[len(out):]]
        except BrokerError as exc:
            out.append({"code": code, "error": str(exc)[:120]})
            continue
        spot = num(data.get("last_price"))
        calls, puts = [], []
        for k, row in (data.get("oc") or {}).items():
            strike = num(k)
            if strike is None:
                continue
            for side, bucket in (("ce", calls), ("pe", puts)):
                o = (row or {}).get(side) or {}
                bucket.append(chain_side(strike, spot, o.get("last_price"), o.get("oi"), o.get("previous_oi"),
                                         o.get("volume"), o.get("implied_volatility")))
        out.append(tape_summary(code, exps[0], calls, puts))
    return out
