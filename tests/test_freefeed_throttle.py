"""A ticker Yahoo does not know must fail on its own and never pause the feed for every other
name; only Yahoo saying too many requests does that. No network: requests.get is replaced."""
import time

import freefeed


class _R:
    def __init__(self, code):
        self.status_code = code


def _run(monkeypatch, codes):
    seq = iter(codes)
    asked = []
    monkeypatch.setattr(freefeed.requests, "get", lambda *a, **k: asked.append(a) or _R(next(seq, codes[-1])))
    monkeypatch.setitem(freefeed._throttle, "until", 0.0)
    monkeypatch.setitem(freefeed._throttle, "n", 0)
    monkeypatch.setattr(freefeed, "_answers", {})
    _run.asked = asked
    return freefeed._get("/v8/finance/chart/X", {})


def test_unknown_symbol_does_not_pause_the_feed(monkeypatch):
    assert _run(monkeypatch, [404]) is None
    assert not freefeed.resting()


def test_a_refusal_is_one_request_and_a_rest_that_grows(monkeypatch):
    """One refused name used to cost ten requests (five browser strings on two hosts), which kept
    the refusal going and left a new desk with no prices (24 December 2026)."""
    assert _run(monkeypatch, [429]) is None
    assert len(_run.asked) == 1 and freefeed.resting()
    assert 50 < freefeed._throttle["until"] - time.time() <= 61
    for low, high in ((110, 121), (290, 301), (290, 301)):
        freefeed._throttle["until"] = 0.0
        freefeed._get("/v8/finance/chart/X", {})
        assert low < freefeed._throttle["until"] - time.time() <= high


def test_no_answer_at_all_pauses_one_minute(monkeypatch):
    def boom(*a, **k):
        raise OSError("offline")
    monkeypatch.setattr(freefeed.requests, "get", boom)
    monkeypatch.setitem(freefeed._throttle, "until", 0.0)
    assert freefeed._get("/x", {}) is None
    assert 0 < freefeed._throttle["until"] - time.time() <= 61


def test_a_good_answer_clears_the_count_and_is_kept_a_few_seconds(monkeypatch):
    monkeypatch.setitem(freefeed._throttle, "n", 2)
    r = _run(monkeypatch, [200])
    freefeed._get("/v8/finance/chart/X", {})
    assert r.status_code == 200 and len(_run.asked) == 1
    assert freefeed._throttle["n"] == 0 and not freefeed.resting()


def test_a_list_is_read_twenty_names_to_a_request(monkeypatch):
    calls = []

    class Batch(_R):
        def __init__(self, names):
            self.status_code, self.names = 200, names

        def json(self):
            return {"spark": {"result": [{"symbol": n, "response": [{"meta": {"regularMarketPrice": 11.0, "currency": "USD"},
                    "indicators": {"quote": [{"close": [9.0, 10.0, 11.0]}]}}]} for n in self.names if n != "ZZZZ"]}}
    monkeypatch.setattr(freefeed.requests, "get", lambda u, params=None, **k: calls.append(u) or Batch(params["symbols"].split(",")))
    monkeypatch.setitem(freefeed._throttle, "until", 0.0)
    monkeypatch.setattr(freefeed, "_answers", {})
    monkeypatch.setattr(freefeed, "_quotes", {})
    names = [f"N{i}" for i in range(23)] + ["BRK.B", "ZZZZ"]
    got = freefeed.quotes(names)
    assert len(calls) == 2 and len(got) == 24 and "ZZZZ" not in got
    assert got["BRK.B"]["prev"] == 10.0 and round(got["BRK.B"]["day_pct"], 6) == 10.0
    freefeed.fresh_quote("BRK.B")["code"] = "changed"
    assert freefeed.quote("BRK.B")["code"] == "BRK.B" and len(calls) == 2


def test_why_empty_tells_unknown_from_paused(monkeypatch):
    _run(monkeypatch, [404])
    assert freefeed.why_empty() == "unknown"
    _run(monkeypatch, [429])
    assert freefeed.why_empty() == "paused"
    # while paused, nothing is asked and the reason stays "paused"
    assert freefeed._get("/x", {}) is None
    assert freefeed.why_empty() == "paused"


def test_exchange_answering_with_nothing_is_not_a_failure(monkeypatch):
    import nse_fund

    def answered(*a, **k):
        nse_fund._answered["ok"] = True
        return []
    for f in ("quarterly_results", "shareholding", "announcements"):
        monkeypatch.setattr(nse_fund, f, answered)
    r = nse_fund.build("ZZQXJ")
    assert r["none_listed"] and r["quarters"] == []

    def silent(*a, **k):
        return []
    for f in ("quarterly_results", "shareholding", "announcements"):
        monkeypatch.setattr(nse_fund, f, silent)
    assert nse_fund.build("ZZQXJ") is None


def test_insiders_name_a_refused_source(monkeypatch):
    import sec_form4
    monkeypatch.setattr(sec_form4, "cik_map", lambda: {"AAPL": ("0000320193", "Apple"), "MSFT": ("0000789019", "Microsoft")})
    monkeypatch.setattr(sec_form4, "_get", lambda *a, **k: None)
    monkeypatch.setattr(sec_form4, "_tx_cache", {})
    out = sec_form4.build(["AAPL", "MSFT"])
    assert out["refused"] == ["AAPL", "MSFT"] and out["all_refused"] and out["_ttl"] == 600


def test_calendar_leaves_a_silent_nasdaq_alone(monkeypatch):
    import calendar_desk as c
    asked = []

    def silent(*a, **k):
        asked.append(k["timeout"])
        raise c.requests.ReadTimeout("no answer")
    monkeypatch.setattr(c.requests, "get", silent)
    monkeypatch.setitem(c._nasdaq, "until", 0.0)
    assert [c.nasdaq_events(s) for s in ("AAPL", "MSFT", "NVDA")] == [None] * 3
    assert asked == [8]
