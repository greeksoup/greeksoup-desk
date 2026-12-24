"""Your names today, the startup guide's ticks and the source check. No network."""
import server
import sources


def test_today_gathers_what_is_read_and_leaves_out_the_market(monkeypatch):
    q = lambda c, p: {"code": c, "ltp": 10.0, "day_pct": p, "name": c}  # noqa: E731
    monkeypatch.setattr(server, "WATCH", {})
    monkeypatch.setattr(server, "WATCH_US", {"AAPL": q("AAPL", 1.0), "NVDA": q("NVDA", -4.0)})
    monkeypatch.setattr(server, "WATCH_GLOBAL", {"^GSPC": q("^GSPC", 9.0), "GC=F": q("GC=F", 8.0), "BTC-USD": q("BTC-USD", 7.0), "7203.T": q("7203.T", 2.0)})
    monkeypatch.setattr(server, "book_positions", lambda m="us": [{"symbol": "AAPL"}] if m == "us" else [])
    today = server.datetime.now().strftime("%Y-%m-%d")
    cal = {"landed": [{"date": today, "symbol": "AAPL", "what": "Current report"}, {"date": today, "symbol": "MSFT", "what": "Annual report"}],
           "upcoming": [{"date": today, "symbol": "AAPL", "what": "Results"}, {"date": "2099-01-01", "symbol": "AAPL", "what": "far"}], "failed": []}
    monkeypatch.setattr(server, "load_last_snapshot", lambda: None)
    monkeypatch.setattr(server, "cache_peek", lambda k: cal if k == "calendar" else {})
    d = server.build_today()
    assert [m["symbol"] for m in d["moves"]] == ["NVDA", "7203.T", "AAPL"] and d["moves"][2]["held"]
    assert d["filed_n"] == 2 and len(d["coming"]) == 1 and d["calendar_ready"]


def test_the_guide_ticks_only_what_the_reader_did(monkeypatch):
    monkeypatch.setattr(server.brokers, "active_id", lambda: "")
    monkeypatch.setattr(server.desk_settings, "read_env", lambda: {})
    monkeypatch.setattr(server, "load_book", lambda: {"positions": [{"symbol": "AAPL", "shares": 10, "example": True}]})
    monkeypatch.setattr(server, "ask_ready", lambda: {"ready": False, "doors": [{"name": "terminal:0", "ready": False}], "default_door": ""})
    done = {s["key"]: s["done"] for s in server.build_guide()["steps"]}
    assert not done["book"] and not done["ai"]


def test_a_source_that_fails_is_a_line_and_never_a_crash(monkeypatch):
    def boom():
        raise ValueError("changed shape")
    monkeypatch.setattr(sources, "CHECKS", [("Good", "x", lambda: (sources.OK, "fine")), ("Odd", "y", boom)])
    monkeypatch.setitem(sources._last, "rows", None)
    rows = sources.check(0)["rows"]
    assert [r["state"] for r in rows] == ["ok", "broken"]
    monkeypatch.setattr(sources.freefeed, "resting", lambda: True)
    assert sources.yahoo_prices()[0] == sources.REST


def test_a_new_desk_has_no_broker_until_one_is_picked(monkeypatch):
    import brokers
    for b in brokers.REGISTRY:
        for f in brokers.load(b).META["fields"]:
            monkeypatch.delenv(f["env"], raising=False)
    monkeypatch.setattr(brokers, "token_path", lambda b=None: "/nowhere")
    monkeypatch.delenv("BROKERS", raising=False)
    monkeypatch.delenv("BROKER", raising=False)
    assert brokers.active_ids() == []
    monkeypatch.setenv("BROKER", "robinhood")
    assert brokers.active_ids() == ["robinhood"]


def test_a_robinhood_sign_in_made_before_the_rule_is_kept(monkeypatch, tmp_path):
    import brokers
    monkeypatch.setattr(brokers, "configured", lambda b: b == "robinhood")
    monkeypatch.delenv("BROKERS", raising=False)
    monkeypatch.delenv("BROKER", raising=False)
    f = tmp_path / "token.txt"
    monkeypatch.setattr(brokers, "token_path", lambda b=None: str(f))
    assert brokers.active_ids() == []
    f.write_text("2026-12-01\nx")
    assert brokers.active_ids() == ["robinhood"]


def test_the_book_keeps_its_last_price_while_the_feed_rests(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "BOOK_QUOTES_PATH", str(tmp_path / "q.json"))
    monkeypatch.setattr(server, "_book_last", {"rows": None})
    monkeypatch.setattr(server, "WATCH_GLOBAL", {})
    monkeypatch.setattr(server, "load_book", lambda: {"cash": [], "positions": [{"symbol": "AAPL", "shares": 10, "avg_cost": 5}]})
    monkeypatch.setattr(server.freefeed, "quotes", lambda s: {})
    monkeypatch.setattr(server, "fetch_yahoo_quote", lambda s: {"ltp": 7.0, "prev": 6.0, "currency": "USD"})
    assert server.build_book()["positions"][0]["as_of"] is None
    monkeypatch.setattr(server, "fetch_yahoo_quote", lambda s: None)
    monkeypatch.setattr(server, "_book_last", {"rows": None})         # a restart: read back from the file
    p = server.build_book()["positions"][0]
    assert p["value"] == 70.0 and p["as_of"]


def test_today_carries_the_brokers_own_lines(monkeypatch):
    for w in ("WATCH", "WATCH_US", "WATCH_GLOBAL"):
        monkeypatch.setattr(server, w, {})
    monkeypatch.setattr(server, "book_positions", lambda m="us": [])
    monkeypatch.setattr(server, "cache_peek", lambda k: {})
    snap = {"at": server.time.time(), "data": {"accounts": {"a": {"equity": [{"code": "KO", "ysym": "KO", "ltp": 70.0, "day_pct": 1.5}, {"code": "PEP", "ltp": 1.0}]}}}}
    monkeypatch.setattr(server, "load_last_snapshot", lambda: snap)
    monkeypatch.setattr(server.freefeed, "quotes", lambda s: {})
    assert [(m["symbol"], m["held"]) for m in server.build_today()["moves"]] == [("KO", True)]
    snap["at"] -= 3 * 86400
    assert server.build_today()["moves"] == []          # an old broker figure is not "last session"
    monkeypatch.setattr(server.freefeed, "quotes", lambda s: {"KO": {"ltp": 71.0, "day_pct": 0.3}})
    assert server.build_today()["moves"][0]["day_pct"] == 0.3
