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
