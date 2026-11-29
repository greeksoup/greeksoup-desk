"""Option chains through the reader's own broker, checked without the network.

Each broker's answer below follows the example its own documentation prints (Tradier's
options expirations and chains, Alpaca's option chain snapshots, Upstox's option contracts
and put/call option chain), cut to the fields the desk reads, with dates moved forward so
they fall inside Flow's window.
"""
import os
import sys
from datetime import date, timedelta

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import brokers  # noqa: E402
import options_us  # noqa: E402
from brokers import alpaca, tradier, upstox  # noqa: E402

D1 = (date.today() + timedelta(days=9)).isoformat()
D2 = (date.today() + timedelta(days=37)).isoformat()
FAR = (date.today() + timedelta(days=400)).isoformat()


class Answer:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.content = b"x"

    def json(self):
        return self._body


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    for mod in (brokers, tradier, alpaca, upstox):
        monkeypatch.setattr(mod, "pace", lambda key, gap: None)
    for name in ("tastytrade", "dhan", "angel_one", "questrade", "groww", "zerodha_kite"):
        monkeypatch.setattr(f"brokers.{name}.pace", lambda key, gap: None)
    monkeypatch.setattr(options_us.time, "sleep", lambda s: None)


def test_option_contract_reads_any_broker_shape():
    c = brokers.option_contract(D1, "call", "250", bid="3.4", ask=3.5, last=0, vol="1105.0", oi=8249, iv=32.5, delta=0.5)
    assert c == {"exp": D1, "cp": "C", "strike": 250.0, "bid": 3.4, "ask": 3.5, "last": None,
                 "vol": 1105, "oi": 8249, "iv": 0.325, "delta": 0.5}
    assert brokers.option_contract(D1, "P", 100, iv=0.21)["iv"] == 0.21
    assert brokers.option_contract("", "C", 100) is None
    assert brokers.option_contract(D1, "X", 100) is None


def _tradier_option(exp, kind, strike, **kw):
    row = {"symbol": f"AAPL{kind}", "root_symbol": "AAPL", "option_type": kind, "strike": strike,
           "expiration_date": exp, "bid": 3.4, "ask": 3.45, "last": 3.45, "volume": 1105,
           "open_interest": 8249, "greeks": {"delta": 0.5, "mid_iv": 0.3, "smv_vol": 0.31}}
    row.update(kw)
    return row


def test_tradier_chain_reads_expirations_then_each_chain(monkeypatch):
    asked = []

    def fake_get(client, path, **params):
        asked.append((path, params))
        if path.endswith("/expirations"):
            return {"expirations": {"date": [D1, D2, FAR]}}
        return {"options": {"option": [
            _tradier_option(params["expiration"], "call", 250),
            _tradier_option(params["expiration"], "put", 250, root_symbol="AAPL1"),   # adjusted root: left out
        ]}}

    monkeypatch.setattr(tradier, "_get", fake_get)
    got = tradier.option_chain({"base": "https://api.tradier.com"}, "AAPL")
    assert got["feed"] == "live"
    assert [p for p, _ in asked] == ["/v1/markets/options/expirations", "/v1/markets/options/chains",
                                    "/v1/markets/options/chains"]
    assert asked[1][1]["greeks"] == "true"
    assert {c["exp"] for c in got["contracts"]} == {D1, D2}             # the far expiry is out of the window
    assert all(c["cp"] == "C" and c["oi"] == 8249 and c["iv"] == 0.3 for c in got["contracts"])
    assert tradier.option_chain({"base": "https://sandbox.tradier.com"}, "AAPL")["feed"] == "delayed"


def test_tradier_chain_none_when_no_options(monkeypatch):
    monkeypatch.setattr(tradier, "_get", lambda client, path, **p: {"expirations": None})
    assert tradier.option_chain({"base": "https://api.tradier.com"}, "XYZ") is None


def test_alpaca_chain_falls_back_to_the_free_feed(monkeypatch):
    sent = []
    yy, mm, dd = D1[2:4], D1[5:7], D1[8:10]
    snap = {"latestQuote": {"ap": 0.16, "bp": 0.15}, "latestTrade": {"p": 0.155},
            "dailyBar": {"v": 900}, "impliedVolatility": 0.42, "greeks": {"delta": -0.2}}

    def fake(url, headers=None, params=None, timeout=None):
        sent.append(params)
        if params["feed"] == "opra":
            return Answer(403, {"message": "subscription does not permit querying recent OPRA data"})
        return Answer(200, {"snapshots": {f"AAPL{yy}{mm}{dd}P00200000": snap,
                                          f"AAPL1{yy}{mm}{dd}P00200000": snap},
                            "next_page_token": None})

    monkeypatch.setattr(alpaca.requests, "get", fake)
    client = {"headers": {}}
    got = alpaca.option_chain(client, "AAPL")
    assert got["feed"] == "indicative" and client["option_feed"] == "indicative"
    assert [p["feed"] for p in sent] == ["opra", "indicative"]
    assert sent[0]["expiration_date_lte"] and sent[0]["limit"] == 1000
    assert got["contracts"] == [{"exp": D1, "cp": "P", "strike": 200.0, "bid": 0.15, "ask": 0.16, "last": 0.155,
                                 "vol": 900, "oi": None, "iv": 0.42, "delta": -0.2}]


def test_upstox_tape_reads_the_nearest_chain(monkeypatch):
    monkeypatch.setattr(upstox, "tape_names", lambda: [("NIFTY", "NFO"), ("NOPE", "NFO")])
    monkeypatch.setattr(upstox.instruments, "lookup", lambda code, exch="NSE": None)
    asked = []

    def side(ltp, oi, prev, iv):
        return {"market_data": {"ltp": ltp, "volume": 10, "oi": oi, "prev_oi": prev, "bid_price": ltp - 1, "ask_price": ltp + 1},
                "option_greeks": {"iv": iv, "delta": 0.5}}

    def fake_get(client, path, **params):
        asked.append((path, params))
        if path == "/option/contract":
            return [{"expiry": D2}, {"expiry": D1}, {"expiry": "2001-01-01"}]
        return [
            {"expiry": D1, "strike_price": 22900, "underlying_spot_price": 22976.2,
             "call_options": side(150, 1000, 800, 14.0), "put_options": side(60, 5000, 4000, 15.0)},
            {"expiry": D1, "strike_price": 23000, "underlying_spot_price": 22976.2,
             "call_options": side(90, 9000, 7000, 13.0), "put_options": side(110, 3000, 3500, 14.5)},
            {"expiry": D1, "strike_price": 21850, "underlying_spot_price": 22976.2,
             "call_options": side(1200, 10, 10, 20.0), "put_options": side(20, 700, 600, 19.0)},
            {"expiry": D1, "strike_price": 24100, "underlying_spot_price": 22976.2,
             "call_options": side(15, 900, 800, 12.0), "put_options": side(1150, 20, 20, 18.0)},
        ]

    monkeypatch.setattr(upstox, "_get", fake_get)
    rows = upstox.tape({"headers": {}})
    assert asked[0] == ("/option/contract", {"instrument_key": "NSE_INDEX|Nifty 50"})
    assert asked[1] == ("/option/chain", {"instrument_key": "NSE_INDEX|Nifty 50", "expiry_date": D1})
    n = rows[0]
    assert n["code"] == "NIFTY" and n["expiry"] == D1 and n["spot"] == 22976.2
    assert n["resistance"] == 23000 and n["support"] == 22900
    assert n["pcr"] == pytest.approx((5000 + 3000 + 700 + 20) / (1000 + 9000 + 10 + 900), rel=1e-3)
    assert n["exp_move_pct"] == pytest.approx((90 + 110) / 22976.2 * 100, rel=1e-3)
    assert rows[1] == {"code": "NOPE", "error": "not an Upstox underlying"}


def _priced(exp, cp, strike, mid, vol, oi, iv):
    return brokers.option_contract(exp, cp, strike, bid=mid - 0.05, ask=mid + 0.05, last=mid, vol=vol, oi=oi, iv=iv)


def test_flow_reads_the_broker_first_and_adds_what_prices_give(monkeypatch, tmp_path):
    monkeypatch.setattr(options_us, "SNAP_DIR", str(tmp_path))
    monkeypatch.setattr(options_us, "PAUSE_FILE", str(tmp_path / "_paused_until"))
    record = [{"exp": D1, "cp": "C", "strike": 100.0, "oi": 4000}, {"exp": D1, "cp": "P", "strike": 100.0, "oi": 3000}]
    monkeypatch.setattr(options_us, "fetch_chain", lambda s: record)
    chain = [_priced(D1, "C", 100, 2.0, 9000, None, 0.30), _priced(D1, "P", 100, 1.8, 400, None, 0.33)]
    for k, iv_p, iv_c in ((90, 0.40, 0.25), (95, 0.36, 0.27), (105, 0.34, 0.24), (110, 0.33, 0.22)):
        chain += [_priced(D2, "P", k, 1.0, 10, 50, iv_p), _priced(D2, "C", k, 1.0, 10, 50, iv_c)]
    broker = {"label": "Tradier", "chain": lambda s: {"spot": None, "contracts": [dict(c) for c in chain], "feed": "live"}}
    out = options_us.build(["AAPL"], {"AAPL"}, spot=lambda s: 100.0, broker=broker)
    n = out["names"][0]
    assert out["broker"] == "Tradier" and n["source"] == "broker" and n["feed"] == "live"
    assert n["call_oi"] == 4000 + 4 * 50 and n["put_oi"] == 3000 + 4 * 50       # open interest filled from the record
    assert n["exp_move"]["pct"] == pytest.approx(3.8)
    assert n["skew"]["pts"] == pytest.approx(12.0)                              # the 95 put at 36% less the 105 call at 24%
    assert n["pcr_vol"] == pytest.approx(440 / 9040, abs=0.01)
    assert n["unusual"][0]["strike"] == 100.0 and n["unusual"][0]["cp"] == "C"


def test_flow_falls_back_to_the_record_when_the_broker_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(options_us, "SNAP_DIR", str(tmp_path))
    monkeypatch.setattr(options_us, "PAUSE_FILE", str(tmp_path / "_paused_until"))
    record = [{"exp": D1, "cp": "C", "strike": 100.0, "oi": 4000}, {"exp": D1, "cp": "P", "strike": 100.0, "oi": 3000}]
    monkeypatch.setattr(options_us, "fetch_chain", lambda s: record)
    calls = []

    def broken(sym):
        calls.append(sym)
        raise brokers.BrokerError("Tradier answered 500.")

    out = options_us.build(["A", "B", "C", "D", "E"], set(), broker={"label": "Tradier", "chain": broken})
    assert len(calls) == 3                                   # three failures in a row: stop asking it this sweep
    assert len(out["names"]) == 5 and all(n["source"] == "record" for n in out["names"])
    assert all(n["exp_move"] is None and n["unusual"] == [] for n in out["names"])


# ---- 2026-11-29.153: tastytrade (Flow), Dhan and Angel One (the India tape) --------------------

from brokers import angel_one, dhan, instruments, tastytrade  # noqa: E402


def test_parse_options_reads_the_nse_list():
    ms = 1798568999000                        # 2026-12-29 23:59:59 India time, as Upstox's list writes it
    rows = [{"segment": "NSE_FO", "instrument_type": "CE", "underlying_symbol": "NIFTY", "expiry": ms,
             "strike_price": 27000.0, "exchange_token": "50978"},
            {"segment": "NSE_FO", "instrument_type": "FUT", "underlying_symbol": "NIFTY", "expiry": ms,
             "strike_price": 0, "exchange_token": "1"},
            {"segment": "NSE_EQ", "trading_symbol": "SBIN", "exchange_token": "3045"}]
    assert instruments.parse_options(rows) == {"NIFTY": [["50978", "2026-12-29", "C", 27000.0]]}


def test_implied_vol_returns_the_volatility_a_price_was_made_with():
    price = options_us._bs("P", 100.0, 95.0, 30 / 365, 0.36)
    assert options_us.implied_vol("P", price, 100.0, 95.0, 30) == pytest.approx(0.36, abs=1e-4)
    assert options_us.implied_vol("C", 0.5, 100.0, 90.0, 30) is None        # below what it is worth now


def _dhan_side(ltp, oi, prev, iv):
    return {"last_price": ltp, "oi": oi, "previous_oi": prev, "volume": 10, "implied_volatility": iv}


def test_dhan_tape_reads_expiries_then_the_chain(monkeypatch):
    monkeypatch.setattr(dhan, "tape_names", lambda: [("NIFTY", "NFO"), ("CNXBAN", "NFO")])
    sent = []

    def fake_post(url, headers=None, json=None, timeout=None):
        sent.append((url.rsplit("/v2", 1)[1], json))
        if url.endswith("/expirylist"):
            return Answer(200, {"data": ["2001-01-01", D2, D1], "status": "success"})
        return Answer(200, {"data": {"last_price": 25812.4, "oc": {
            "25800.000000": {"ce": _dhan_side(140.2, 6234500, 5987000, 13.7), "pe": _dhan_side(124.8, 5876250, 5612000, 13.9)},
            "26500.000000": {"ce": _dhan_side(20.0, 9000000, 8000000, 12.0), "pe": _dhan_side(700.0, 100, 100, 15.0)},
            "25000.000000": {"ce": _dhan_side(820.0, 100, 100, 16.0), "pe": _dhan_side(25.0, 8000000, 7000000, 17.0)},
        }}, "status": "success"})

    monkeypatch.setattr(dhan.requests, "post", fake_post)
    rows = dhan.tape({"headers": {}})
    assert sent[0] == ("/optionchain/expirylist", {"UnderlyingScrip": 13, "UnderlyingSeg": "IDX_I"})
    assert sent[1] == ("/optionchain", {"UnderlyingScrip": 13, "UnderlyingSeg": "IDX_I", "Expiry": D1})
    assert sent[2][1]["UnderlyingScrip"] == 25                               # CNXBAN is Bank Nifty
    n = rows[0]
    assert n["code"] == "NIFTY" and n["expiry"] == D1 and n["spot"] == 25812.4
    assert n["resistance"] == 26500 and n["support"] == 25000
    assert n["exp_move_pct"] == pytest.approx((140.2 + 124.8) / 25812.4 * 100, rel=1e-3)


def test_dhan_tape_without_the_data_plan_says_so_on_every_row(monkeypatch):
    monkeypatch.setattr(dhan, "tape_names", lambda: [("NIFTY", "NFO"), ("CNXBAN", "NFO")])
    monkeypatch.setattr(dhan.requests, "post", lambda *a, **k: Answer(400, {"errorCode": "DH-902"}))
    rows = dhan.tape({"headers": {}})
    assert [r["code"] for r in rows] == ["NIFTY", "CNXBAN"]
    assert all("Data API plan" in r["error"] for r in rows)


def test_angel_tape_prices_the_strikes_around_the_money(monkeypatch):
    monkeypatch.setattr(angel_one, "tape_names", lambda: [("NIFTY", "NFO"), ("NOPE", "NFO")])
    listed = []
    for i, k in enumerate(range(24000, 26050, 50)):              # 41 strikes, 82 contracts
        listed += [{"token": f"C{k}", "exp": D1, "cp": "C", "strike": float(k)},
                   {"token": f"P{k}", "exp": D1, "cp": "P", "strike": float(k)}]
    listed.append({"token": "FAR", "exp": D2, "cp": "C", "strike": 25000.0})
    monkeypatch.setattr(angel_one.instruments, "options", lambda name: listed if name == "NIFTY" else [])
    calls = []

    def fake_call(method, path, headers, payload=None):
        calls.append((path, payload))
        if path.endswith("/optionGreek"):
            return [{"strikePrice": f"{k}.000000", "optionType": "CE", "delta": str(max(0.01, min(0.99, 0.5 - (k - 25000) / 2000))),
                     "impliedVolatility": "16.33", "tradeVolume": "24048.00"} for k in range(24000, 26050, 50)]
        toks = payload["exchangeTokens"]["NFO"]
        fetched = []
        for t in toks:
            k = float(t[1:])
            call = t[0] == "C"
            ltp = max(5.0, (25000 - k) + 100) if call else max(5.0, (k - 25000) + 90)
            oi = 900000 if (call and k == 25500) else 800000 if (not call and k == 24500) else 1000
            fetched.append({"symbolToken": t, "ltp": ltp, "opnInterest": oi, "tradeVolume": 50})
        return {"fetched": fetched, "unfetched": []}

    monkeypatch.setattr(angel_one, "_call", fake_call)
    rows = angel_one.tape({"headers": {}})
    greek = calls[0]
    assert greek[0].endswith("/marketData/v1/optionGreek")
    assert greek[1]["name"] == "NIFTY" and len(greek[1]["expirydate"]) == 9 and greek[1]["expirydate"].isupper()
    quoted = [t for p, body in calls[1:] for t in body["exchangeTokens"]["NFO"]]
    assert len(calls) == 3 and len(quoted) == 82 and "FAR" not in quoted   # fifty a call, nearest expiry only
    n = rows[0]
    assert n["code"] == "NIFTY" and n["expiry"] == D1
    assert n["spot"] == pytest.approx(25000 + 100 - 90)                      # put-call parity at the 25000 strike
    assert n["resistance"] == 25500 and n["support"] == 24500
    assert n["flow_pcr"] is None                                             # SmartAPI gives no previous OI
    assert rows[1] == {"code": "NOPE", "error": "no NSE options for this name"}


def _occ_sym(exp, cp, strike):
    return "AAPL  " + exp[2:4] + exp[5:7] + exp[8:10] + cp + f"{int(strike * 1000):08d}"


def test_tastytrade_chain_prices_the_strikes_nearest_the_money(monkeypatch):
    syms = [_occ_sym(e, cp, k) for e in (D1, D2, FAR) for cp in "CP" for k in (100, 150, 200, 205, 250)]
    sent = []

    def fake_get(url, params=None, headers=None, timeout=None):
        sent.append((url.split(".com", 1)[1], params))
        if "/option-chains/" in url:
            return Answer(200, {"data": {"items": [
                {"root-symbol": "AAPL", "underlying-symbol": "AAPL", "symbols": syms},
                {"root-symbol": "AAPL1", "underlying-symbol": "AAPL", "symbols": ["AAPL1 " + syms[0][6:]]}]}})
        if params.get("equity"):
            return Answer(200, {"data": {"items": [{"symbol": "AAPL", "last": "200.0"}]}})
        asked = params["equity-option"].split(",")
        return Answer(200, {"data": {"items": [
            {"symbol": s.replace("AAPL  ", "AAPL "), "bid": "3.40", "ask": "3.50", "last": "3.45", "volume": "1105.0"}
            for s in asked]}})

    monkeypatch.setattr(tastytrade.requests, "get", fake_get)
    monkeypatch.setattr(tastytrade, "_access", lambda client: "pass")
    got = tastytrade.option_chain({"cfg": {}}, "aapl")
    assert sent[0][0] == "/option-chains/AAPL/compact"
    asked = sent[2][1]["equity-option"].split(",")
    assert len(asked) == 16                                  # 150 to 250 (within 25% of 200), two expiries, C and P
    assert not any(s[6:12] == FAR[2:4] + FAR[5:7] + FAR[8:10] for s in asked)
    assert got["spot"] == 200.0 and got["feed"] == "live" and len(got["contracts"]) == 16
    c = got["contracts"][0]
    assert c["bid"] == 3.4 and c["vol"] == 1105 and c["oi"] is None and c["iv"] is None


def test_tastytrade_chain_none_without_options_and_error_unfunded(monkeypatch):
    monkeypatch.setattr(tastytrade, "_access", lambda client: "pass")
    monkeypatch.setattr(tastytrade.requests, "get", lambda url, **k: Answer(404, {}))
    assert tastytrade.option_chain({"cfg": {}}, "XYZ") is None

    def unfunded(url, params=None, **k):
        if "/option-chains/" in url:
            return Answer(200, {"data": {"items": [{"root-symbol": "AAPL", "symbols": [_occ_sym(D1, "C", 200)]}]}})
        return Answer(403, {"error": {"message": "User not permitted access"}})

    monkeypatch.setattr(tastytrade.requests, "get", unfunded)
    with pytest.raises(brokers.BrokerError, match="funded"):
        tastytrade.option_chain({"cfg": {}}, "AAPL")


def test_flow_with_a_partial_chain_takes_the_rest_from_the_record_and_works_out_iv(monkeypatch, tmp_path):
    monkeypatch.setattr(options_us, "SNAP_DIR", str(tmp_path))
    monkeypatch.setattr(options_us, "PAUSE_FILE", str(tmp_path / "_paused_until"))
    days = (date.fromisoformat(D2) - date.today()).days
    priced = []
    for k, cp, v in ((90, "P", 0.40), (95, "P", 0.36), (100, "P", 0.30), (100, "C", 0.30), (105, "C", 0.24), (110, "C", 0.22)):
        px = options_us._bs(cp, 100.0, k, days / 365, v)
        priced.append(brokers.option_contract(D2, cp, k, bid=px - 0.001, ask=px + 0.001, last=px, vol=10))
    record = [{"exp": D2, "cp": "C", "strike": 300.0, "oi": 7000}, {"exp": D2, "cp": "P", "strike": 95.0, "oi": 500}]
    monkeypatch.setattr(options_us, "fetch_chain", lambda s: record)
    broker = {"label": "tastytrade", "chain": lambda s: {"spot": 100.0, "contracts": [dict(c) for c in priced], "feed": "live"}}
    n = options_us.build(["AAPL"], set(), broker=broker)["names"][0]
    assert n["call_oi"] == 7000 and n["put_oi"] == 500                      # the far call joins from the record
    assert n["skew"]["pts"] == pytest.approx(12.0, abs=0.2)                  # 36% less 24%, worked out from prices


# ---- 2026-11-29.154: Questrade (Flow), Zerodha and Groww (the India tape) ------------------

from brokers import groww, questrade, zerodha_kite  # noqa: E402


def test_questrade_chain_filters_each_expiry_around_the_price(monkeypatch):
    monkeypatch.setattr(questrade, "_symbol_id", lambda client, code: 27426)
    t1, t2, tf = (f"{d}T00:00:00.000000-05:00" for d in (D1, D2, FAR))

    def fake_get(client, path):
        if path.endswith("/options"):
            return {"optionChain": [{"expiryDate": tf}, {"expiryDate": t2}, {"expiryDate": t1}]}
        return {"quotes": [{"lastTradePrice": 100.0}]}

    posted = []

    def fake_post(client, path, body):
        posted.append(body["filters"][0])
        e = body["filters"][0]["expiryDate"][:10]
        tag = date.fromisoformat(e).strftime("%d%b%y")
        return {"optionQuotes": [
            {"symbol": f"MSFT{tag}C100.00", "bidPrice": 4.9, "askPrice": 4.95, "lastTradePrice": 4.93, "volume": 12,
             "openInterest": 2292, "volatility": 52.374257, "delta": 0.5, "delay": 0},
            {"symbol": f"MSFT{tag}P95.50", "bidPrice": 1.0, "askPrice": 1.1, "lastTradePrice": 1.05, "volume": 3,
             "openInterest": 10, "volatility": 61.0, "delta": -0.3, "delay": 15}]}

    monkeypatch.setattr(questrade, "_get", fake_get)
    monkeypatch.setattr(questrade, "_post", fake_post)
    got = questrade.option_chain({}, "MSFT")
    assert [f["expiryDate"] for f in posted] == [t1, t2]                    # the far expiry is out of the window
    assert posted[0]["underlyingId"] == 27426 and posted[0]["minstrikePrice"] == 75 and posted[0]["maxstrikePrice"] == 125
    assert got["spot"] == 100.0 and got["feed"] == "delayed"
    c = got["contracts"][0]
    assert c == {"exp": D1, "cp": "C", "strike": 100.0, "bid": 4.9, "ask": 4.95, "last": 4.93,
                 "vol": 12, "oi": 2292, "iv": pytest.approx(0.52374257), "delta": 0.5}
    assert got["contracts"][1]["strike"] == 95.5 and got["contracts"][1]["cp"] == "P"


def _india_chain_case():
    """Nifty at 25000: call wall 25500, put wall 24500, 25000 straddle 100 + 90."""
    rows = {}
    for k in range(24000, 26050, 50):
        c_ltp = max(5.0, (25000 - k) + 100)
        p_ltp = max(5.0, (k - 25000) + 90)
        c_oi = 900000 if k == 25500 else 1000
        p_oi = 800000 if k == 24500 else 1000
        rows[k] = (c_ltp, c_oi, p_ltp, p_oi)
    return rows


def test_groww_tape_reads_the_chain_for_the_nearest_expiry(monkeypatch):
    monkeypatch.setattr(groww, "tape_names", lambda: [("CNXBAN", "NFO"), ("NOPE", "NFO")])
    monkeypatch.setattr(groww.instruments, "options", lambda name: [{"exp": D2}, {"exp": D1}, {"exp": "2001-01-01"}]
                        if name == "BANKNIFTY" else [])
    asked = []

    def fake_get(client, path):
        asked.append(path)
        return {"underlying_ltp": 25010.0, "strikes": {
            str(k): {"CE": {"ltp": c, "open_interest": co, "volume": 5, "greeks": {"iv": 25.3}},
                     "PE": {"ltp": p, "open_interest": po, "volume": 9, "greeks": {"iv": 26.0}}}
            for k, (c, co, p, po) in _india_chain_case().items()}}

    monkeypatch.setattr(groww, "_get", fake_get)
    rows = groww.tape({"headers": {}})
    assert asked == [f"/option-chain/exchange/NSE/underlying/BANKNIFTY?expiry_date={D1}"]
    n = rows[0]
    assert n["code"] == "CNXBAN" and n["expiry"] == D1 and n["spot"] == 25010.0
    assert n["resistance"] == 25500 and n["support"] == 24500 and n["flow_pcr"] is None
    assert rows[1] == {"code": "NOPE", "error": "no NSE options for this name"}


def test_zerodha_tape_reads_its_instrument_list_then_quotes(monkeypatch):
    monkeypatch.setattr(zerodha_kite, "tape_names", lambda: [("NIFTY", "NFO")])
    lines = ["instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange"]
    for k in _india_chain_case():
        for cp in ("CE", "PE"):
            lines.append(f"1,2,NIFTYX{k}{cp},\"NIFTY\",0,{D1},{k},0.05,65,{cp},NFO-OPT,NFO")
    lines.append(f"1,2,NIFTYFAR,\"NIFTY\",0,{D2},25000,0.05,65,CE,NFO-OPT,NFO")
    lines.append(f"1,2,NIFTYFUT,\"NIFTY\",0,{D1},0,0.05,65,FUT,NFO-FUT,NFO")
    gz = __import__("gzip").compress("\n".join(lines).encode())
    sent = []

    class Raw(Answer):
        def __init__(self, content):
            super().__init__(200, {})
            self.content = content

    def fake_get(url, headers=None, params=None, timeout=None):
        if url.endswith("/instruments/NFO"):
            return Raw(gz)
        keys = [v for _, v in params]
        sent.append(keys)
        if keys == ["NSE:NIFTY 50"]:
            return Answer(200, {"status": "success", "data": {"NSE:NIFTY 50": {"last_price": 25000.0}}})
        data = {}
        for key in keys:
            k = int(key[10:-2])
            c, co, p, po = _india_chain_case()[k]
            call = key.endswith("CE")
            data[key] = {"last_price": c if call else p, "oi": co if call else po, "volume": 7}
        return Answer(200, {"status": "success", "data": data})

    monkeypatch.setattr(zerodha_kite.requests, "get", fake_get)
    client = {"headers": {}}
    rows = zerodha_kite.tape(client)
    assert sent[0] == ["NSE:NIFTY 50"] and len(sent[1]) == 82 and "NFO:NIFTYFAR" not in sent[1]
    n = rows[0]
    assert n["expiry"] == D1 and n["spot"] == 25000.0
    assert n["resistance"] == 25500 and n["support"] == 24500
    assert n["exp_move_pct"] == pytest.approx(190 / 25000 * 100, rel=1e-3)
    assert "nfo" in client                                                   # the list is kept for the day


def test_zerodha_tape_on_the_free_plan_says_so(monkeypatch):
    monkeypatch.setattr(zerodha_kite, "tape_names", lambda: [("NIFTY", "NFO")])
    monkeypatch.setattr(zerodha_kite, "_nfo_options", lambda client: {"NIFTY": [("NIFTYX", D1, "C", 25000.0)]})
    monkeypatch.setattr(zerodha_kite.requests, "get",
                        lambda *a, **k: Answer(403, {"status": "error", "error_type": "PermissionException"}))
    assert zerodha_kite.tape({"headers": {}}) == [{"code": "NIFTY", "error": "Zerodha's market data needs the paid Kite Connect plan."}]


def test_flow_fills_expiries_past_the_brokers_first_eight_from_the_record(monkeypatch, tmp_path):
    """2026-11-30.155: a broker with open interest on every contract (Tradier, Questrade) still
    gets the expiries it did not send from the record, so the monthly a few weeks out counts."""
    monkeypatch.setattr(options_us, "SNAP_DIR", str(tmp_path))
    monkeypatch.setattr(options_us, "PAUSE_FILE", str(tmp_path / "_paused_until"))
    record = [{"exp": D1, "cp": "C", "strike": 100.0, "oi": 4000}, {"exp": D2, "cp": "P", "strike": 90.0, "oi": 90000}]
    monkeypatch.setattr(options_us, "fetch_chain", lambda s: record)
    chain = [_priced(D1, "C", 100, 2.0, 50, 4100, 0.30), _priced(D1, "P", 100, 1.8, 40, 3000, 0.31)]
    broker = {"label": "Tradier", "chain": lambda s: {"spot": 100.0, "contracts": [dict(c) for c in chain], "feed": "live"}}
    n = options_us.build(["AAPL"], set(), broker=broker)["names"][0]
    assert n["call_oi"] == 4100                                  # the broker's own figure is kept
    assert n["put_oi"] == 3000 + 90000                            # the later expiry joins from the record
