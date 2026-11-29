"""US options positioning from the official public record of open interest. READ-ONLY.

The desk port of the options-tape method: take a daily snapshot of open
interest to disk, then read positioning from it: put/call by open interest,
the call and put walls, the biggest standing positions, and day-over-day
open-interest builds (fresh positioning) against the previous snapshot.

Source: OCC Series Search (marketdata.theocc.com/series-search), the options
clearing house's free per-underlying file. Keyless, tab-separated text, one
row per series: product symbol, expiry year/month/day, strike integer and
decimals, C/P, call open interest, put open interest, position limit. It
carries open interest only (no prices, volume or implied volatility), updated
once a day after the close, so the expected move, skew and volume-based
unusual strikes of the old CBOE reader are gone. CBOE closed its free delayed
chain files to automated readers on 20 Nov 2026; this replaced it.

Adjusted series (a root like 2AAPL after a corporate action) are left out:
their deliverable is not 100 plain shares. Twenty refusals in a row (a block,
an error page, the network) stop the sweep and pause the reader for six hours,
so a closed door is never hammered. Describe-only: no thesis call.

A US broker that serves option chains (brokers/<file>.option_chain: Tradier,
Alpaca, tastytrade, Questrade) is read first, through the reader's own connection on this computer:
prices, volume and implied volatility come back, and with them the expected
move, the skew, put/call by volume and the unusual strikes. Open interest the
broker does not carry is taken from the public record. A name the broker
cannot answer falls back to the public record alone. Where the broker prices
only part of the chain (tastytrade, the strikes nearest the money), the rest
joins from the public record with open interest alone, and implied volatility
the broker does not send is worked out from the price.
"""

import json
import os
import time
from datetime import datetime, timedelta

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(HERE, "cache", "optsnap")
os.makedirs(SNAP_DIR, exist_ok=True)
PAUSE_FILE = os.path.join(SNAP_DIR, "_paused_until")

SOURCE = "https://marketdata.theocc.com/series-search"
UA = {"User-Agent": "GreekSoup-Desk (open-source research desk)"}

WINDOW_DAYS = 90        # expiries considered for positioning metrics
SNAP_KEEP_DAYS = 14     # pruned beyond this
BREAKER = 20            # refusals in a row that stop the sweep
PAUSE_HOURS = 6

REFUSED = "refused"     # the source did not answer (block, error page, network)


def _root(sym):
    """The symbol as the clearing house writes it: BRK.B -> BRKB."""
    return sym.upper().replace(".", "").replace("-", "").replace("/", "")


def parse_series(text, sym, today=None):
    """The Series Search text -> contracts in the window, or [] when none are listed."""
    today = today or datetime.now().date()
    horizon = today + timedelta(days=WINDOW_DAYS)
    root = _root(sym)
    out = []
    for line in (text or "").splitlines():
        f = [x.strip() for x in line.split("\t")]
        f = [x for x in f if x != ""]
        if len(f) < 10 or f[0] != root:
            continue                          # header lines and adjusted roots (2AAPL)
        try:
            exp = datetime(int(f[1]), int(f[2]), int(f[3])).date()
            strike = int(f[4]) + int(f[5]) / 1000
            cp = f[6]                         # "C P", "C" or "P": which sides are listed
            call_oi, put_oi = int(f[7]), int(f[8])
        except (ValueError, IndexError):
            continue
        if exp <= today or exp > horizon:
            continue                          # today's expiry is closing out, not positioning
        e = exp.strftime("%Y-%m-%d")
        if "C" in cp:
            out.append({"exp": e, "cp": "C", "strike": strike, "oi": call_oi})
        if "P" in cp:
            out.append({"exp": e, "cp": "P", "strike": strike, "oi": put_oi})
    return out


def fetch_chain(sym):
    """Open interest in the window: a list of contracts, None for no listed options, or REFUSED."""
    try:
        r = requests.get(SOURCE, params={"symbolType": "U", "symbol": _root(sym)}, headers=UA, timeout=20)
    except Exception:  # noqa: BLE001
        return REFUSED
    text = r.text or ""
    if r.status_code != 200 or "<html" in text[:500].lower():
        return REFUSED
    if "Series Search Results" not in text:
        return None                           # "Invalid symbol." / "No data exists": no listed options
    return parse_series(text, sym) or None


def _key(c):
    return f"{c['exp']}{c['cp']}{c['strike']:g}"


def save_snapshot(sym, contracts, day):
    """Persist today's OI per contract: tomorrow's build baseline."""
    try:
        with open(os.path.join(SNAP_DIR, f"{sym}_{day}.json"), "w") as fh:
            json.dump({_key(c): c["oi"] for c in contracts}, fh)
    except OSError:
        pass


def load_prev_snapshot(sym, day):
    """Most recent snapshot BEFORE `day` -> (date, {key: oi}), or (None, {})."""
    try:
        mine = sorted(f for f in os.listdir(SNAP_DIR)
                      if f.startswith(f"{sym}_") and f.endswith(".json")
                      and f[len(sym) + 1:-5] < day)
    except OSError:
        return None, {}
    if not mine:
        return None, {}
    f = mine[-1]
    try:
        with open(os.path.join(SNAP_DIR, f)) as fh:
            return f[len(sym) + 1:-5], json.load(fh)
    except (OSError, ValueError):
        return None, {}


def prune_snapshots():
    cutoff = (datetime.now() - timedelta(days=SNAP_KEEP_DAYS)).strftime("%Y-%m-%d")
    try:
        for f in os.listdir(SNAP_DIR):
            if f.endswith(".json") and f[:-5].rsplit("_", 1)[-1] < cutoff:
                os.remove(os.path.join(SNAP_DIR, f))
    except OSError:
        pass


def _mid(c):
    b, a = c.get("bid"), c.get("ask")
    if b and a and a >= b:
        return (a + b) / 2
    return c.get("last") or 0


def analyze(sym, contracts, prev_date, prev_oi, spot=None):
    """Positioning from one chain. Open interest alone gives put/call, the walls, the biggest
    positions and the builds. When the contracts carry prices, volume or implied volatility
    (a broker's chain), the expected move, the skew, put/call by volume and the unusual
    strikes come back too; without them those stay None and the page leaves them out."""
    calls = [c for c in contracts if c["cp"] == "C"]
    puts = [c for c in contracts if c["cp"] == "P"]
    call_oi, put_oi = sum(c.get("oi") or 0 for c in calls), sum(c.get("oi") or 0 for c in puts)
    has_vol = any(c.get("vol") is not None for c in contracts)
    has_px = any(c.get("bid") or c.get("ask") or c.get("last") for c in contracts)
    has_iv = any(c.get("iv") for c in contracts)
    call_vol = sum(c.get("vol") or 0 for c in calls) if has_vol else None
    put_vol = sum(c.get("vol") or 0 for c in puts) if has_vol else None

    # OI walls: the strikes where positioning is stacked (near-term window)
    def _wall(rows):
        agg = {}
        for c in rows:
            agg[c["strike"]] = agg.get(c["strike"], 0) + (c.get("oi") or 0)
        agg = {k: v for k, v in agg.items() if v > 0}
        if not agg:
            return None
        k = max(agg, key=agg.get)
        return {"strike": k, "oi": agg[k]}

    # the biggest standing positions: single contracts with the most open interest
    biggest = sorted((c for c in contracts if (c.get("oi") or 0) > 0), key=lambda c: -c["oi"])[:8]
    biggest = [{"exp": c["exp"], "cp": c["cp"], "strike": c["strike"], "oi": c["oi"]} for c in biggest]

    today = datetime.now().date()
    expiries = sorted({c["exp"] for c in contracts})

    # ATM straddle on the nearest expiry at least 2 days out = the move the market has paid for
    exp_move = None
    if has_px and spot:
        for e in expiries:
            dte = (datetime.strptime(e, "%Y-%m-%d").date() - today).days
            if dte < 2:
                continue
            ec = [c for c in calls if c["exp"] == e]
            ep = [c for c in puts if c["exp"] == e]
            if not ec or not ep:
                continue
            k = min((c["strike"] for c in ec), key=lambda s: abs(s - spot))
            cm = next((_mid(c) for c in ec if c["strike"] == k), 0)
            pm = next((_mid(c) for c in ep if c["strike"] == k), 0)
            if cm and pm:
                exp_move = {"exp": e, "dte": dte, "pct": round((cm + pm) / spot * 100, 2), "strike": k}
                break

    # 5% skew on the first expiry 20 days or more out: put IV minus call IV
    skew = None
    if has_iv and spot:
        for e in expiries:
            dte = (datetime.strptime(e, "%Y-%m-%d").date() - today).days
            if dte < 20:
                continue
            pv = [c for c in puts if c["exp"] == e and c.get("iv")]
            cv = [c for c in calls if c["exp"] == e and c.get("iv")]
            if len(pv) < 3 or len(cv) < 3:
                continue
            p_iv = min(pv, key=lambda c: abs(c["strike"] - spot * 0.95))["iv"]
            c_iv = min(cv, key=lambda c: abs(c["strike"] - spot * 1.05))["iv"]
            skew = {"exp": e, "put_iv": round(p_iv * 100, 1), "call_iv": round(c_iv * 100, 1),
                    "pts": round((p_iv - c_iv) * 100, 1)}
            break

    # unusual strikes: today's volume at least twice the open interest, with real premium.
    # Contracts expiring today are left out: same-day volume is churn, not positioning.
    unusual = []
    if has_vol and has_px:
        today_s = today.strftime("%Y-%m-%d")
        for c in contracts:
            v, oi = c.get("vol") or 0, c.get("oi") or 0
            if c["exp"] > today_s and v >= 200 and v >= 2 * max(oi, 1):
                prem = _mid(c) * v * 100
                if prem >= 25_000:
                    unusual.append({"exp": c["exp"], "cp": c["cp"], "strike": c["strike"],
                                    "vol": v, "oi": oi, "prem": round(prem)})
        unusual.sort(key=lambda u: -u["prem"])

    # day-over-day OI builds vs the previous snapshot
    builds = []
    if prev_oi:
        for c in contracts:
            if c.get("oi") is None:
                continue
            d = c["oi"] - prev_oi.get(_key(c), 0)
            if d >= 250:
                builds.append({"exp": c["exp"], "cp": c["cp"], "strike": c["strike"],
                               "oi": c["oi"], "d_oi": d})
        builds.sort(key=lambda b: -b["d_oi"])

    return {
        "symbol": sym, "spot": spot,
        "pcr_oi": round(put_oi / call_oi, 2) if call_oi else None,
        "pcr_vol": round(put_vol / call_vol, 2) if call_vol else None,
        "call_oi": call_oi, "put_oi": put_oi, "call_vol": call_vol, "put_vol": put_vol,
        "call_wall": _wall(calls), "put_wall": _wall(puts),
        "expiries": len(expiries),
        "biggest": biggest,
        "exp_move": exp_move, "skew": skew, "unusual": unusual[:8],
        "builds": builds[:8], "builds_vs": prev_date,
    }


def _paused():
    try:
        with open(PAUSE_FILE) as fh:
            return fh.read().strip() > datetime.now().strftime("%Y-%m-%d %H:%M")
    except OSError:
        return False


def _pause():
    try:
        with open(PAUSE_FILE, "w") as fh:
            fh.write((datetime.now() + timedelta(hours=PAUSE_HOURS)).strftime("%Y-%m-%d %H:%M"))
    except OSError:
        pass


def merge_oi(contracts, record):
    """Fill open interest the broker did not carry from the public record's contracts. Contracts
    the broker did not price (tastytrade prices only the strikes nearest the money) join from the
    record with their open interest alone, so the put/call totals and walls cover the whole chain."""
    if not record or record == REFUSED:
        return contracts
    oi = {_key(c): c["oi"] for c in record}
    seen = set()
    for c in contracts:
        seen.add(_key(c))
        if c.get("oi") is None:
            c["oi"] = oi.get(_key(c))
    return contracts + [dict(c) for c in record if _key(c) not in seen]


RATE = 0.04     # a round risk-free rate; implied volatility here feeds the skew, a difference


def _bs(cp, s, k, t, v):
    from math import erf, exp, log, sqrt
    n = lambda x: 0.5 * (1 + erf(x / sqrt(2)))     # noqa: E731
    d1 = (log(s / k) + (RATE + v * v / 2) * t) / (v * sqrt(t))
    d2 = d1 - v * sqrt(t)
    if cp == "C":
        return s * n(d1) - k * exp(-RATE * t) * n(d2)
    return k * exp(-RATE * t) * n(-d2) - s * n(-d1)


def implied_vol(cp, price, spot, strike, days):
    """Black-Scholes implied volatility from an option's price, by halving the range; None when
    the price sits outside what any volatility gives (below intrinsic, or no time left)."""
    from math import exp
    if not (price and spot and strike and days and days > 0):
        return None
    t = days / 365.0
    intrinsic = max(0.0, spot - strike * exp(-RATE * t)) if cp == "C" else max(0.0, strike * exp(-RATE * t) - spot)
    if price <= intrinsic or price >= (spot if cp == "C" else strike):
        return None
    lo, hi = 0.005, 5.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if _bs(cp, spot, strike, t, mid) > price:
            hi = mid
        else:
            lo = mid
    v = (lo + hi) / 2
    return v if 0.01 < v < 4.9 else None


def fill_iv(contracts, spot):
    """Work implied volatility out from the mid price where the broker sent prices without it."""
    if not spot:
        return contracts
    today = datetime.now().date()
    for c in contracts:
        if c.get("iv") is None and (c.get("bid") or c.get("last")):
            try:
                days = (datetime.strptime(c["exp"], "%Y-%m-%d").date() - today).days
            except (KeyError, ValueError):
                continue
            c["iv"] = implied_vol(c["cp"], _mid(c), spot, c["strike"], days)
    return contracts


def _from_broker(broker, sym):
    """One name through the broker's own chain -> (contracts, spot, feed), or None to fall back.
    Contracts outside the window, or expiring today, are dropped, as the public record's are."""
    try:
        got = broker["chain"](sym)
    except Exception:  # noqa: BLE001  any broker trouble: this name falls back to the public record
        broker["misses"] = broker.get("misses", 0) + 1
        return None
    if not got or not got.get("contracts"):
        return None
    broker["misses"] = 0
    today = datetime.now().date()
    horizon = (today + timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    today_s = today.strftime("%Y-%m-%d")
    cs = [c for c in got["contracts"] if today_s < c["exp"] <= horizon]
    return (cs, got.get("spot"), got.get("feed") or "live") if cs else None


def build(symbols, held, spot=None, broker=None):
    """Snapshot + analyze every name; about a second between names keeps the source happy.
    `spot` is an optional symbol -> price lookup for the ladder; the figures stand without it.
    `broker` is {"label": "Tradier", "chain": callable(sym)} when the reader's US broker serves
    option chains; it is asked first, and three failures in a row stop asking it this sweep."""
    day = datetime.now().strftime("%Y-%m-%d")
    out = {"names": [], "skipped": [], "window_days": WINDOW_DAYS,
           "ts": datetime.now().strftime("%Y-%m-%d %H:%M"), "stopped": False,
           "broker": broker["label"] if broker else None}
    prune_snapshots()
    record_paused = _paused()
    refused = 0
    for sym in symbols:
        via = None
        if broker and broker.get("misses", 0) < 3:
            via = _from_broker(broker, sym)
        if via:
            chain, px, feed = via
            # Brokers price only the first expiries of the window (and tastytrade only the strikes
            # near the money), so the public record always fills the rest: open interest the broker
            # lacks, and every contract it did not send, so the totals and walls cover the window.
            if not record_paused:
                rec = fetch_chain(sym)
                chain = merge_oi(chain, rec if isinstance(rec, list) else None)
                time.sleep(0.4)
        else:
            if record_paused:
                out["skipped"].append(sym)
                continue
            chain = fetch_chain(sym)
            if chain == REFUSED:
                refused += 1
                out["skipped"].append(sym)
                if refused >= BREAKER:
                    _pause()
                    record_paused = True
                    out["stopped"] = not broker
                time.sleep(1.0)
                continue
            refused = 0
            if chain is None:
                out["skipped"].append(sym)
                time.sleep(0.4)
                continue
            px, feed = None, None
        prev_date, prev_oi = load_prev_snapshot(sym, day)
        with_oi = [c for c in chain if c.get("oi") is not None]
        if with_oi:
            save_snapshot(sym, with_oi, day)
        if px is None and spot:
            try:
                px = spot(sym)
            except Exception:  # noqa: BLE001
                px = None
        if feed:
            fill_iv(chain, px)
        m = analyze(sym, chain, prev_date, prev_oi, px)
        m["held"] = sym in held
        m["source"] = "broker" if feed else "record"
        m["feed"] = feed
        out["names"].append(m)
        if not feed:
            time.sleep(1.0)
    if record_paused and not out["names"]:
        out["stopped"] = True
    out["names"].sort(key=lambda n: (not n["held"], n["symbol"]))
    return out
