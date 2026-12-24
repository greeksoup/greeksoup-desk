"""Revenue, EPS and EBITDA put back into the free statements. No network."""
import sec_facts


def _e(start, end, val, filed):
    return {"start": start, "end": end, "val": val, "filed": filed}


GAAP = {"Revenues": {"units": {"USD": [_e("2025-01-01", "2025-12-31", 182, "2026-02-13"), _e("2025-10-01", "2025-12-31", 45, "2026-02-13")]}},
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [_e("2025-01-01", "2025-12-31", 60, "2026-02-13")]}},
        "EarningsPerShareDiluted": {"units": {"USD/shares": [_e("2024-09-29", "2025-09-27", 7.0, "2025-10-31"), _e("2024-09-29", "2025-09-27", 7.46, "2026-10-30"),
                                                             _e("2025-01-01", "2025-12-31", 20.02, "2026-02-13")]}}}


def test_revenue_is_cost_plus_gross_profit_and_ebitda_is_filled():
    st = {"currency": "TWD", "inc_a": [{"date": "2025-12-31", "costOfRevenue": 60.0, "grossProfit": 40.0, "operatingIncome": 30.0, "depreciationAndAmortization": 5.0, "netIncome": 9.0}]}
    r = sec_facts.fill(st, GAAP)["inc_a"][0]
    assert (r["revenue"], r["ebitda"]) == (100.0, 35.0)
    assert "epsDiluted" not in r        # filings in another currency are not mixed in


def test_a_bank_reads_its_filed_total_and_never_the_contract_part():
    st = {"currency": "USD", "inc_a": [{"date": "2025-12-31", "netIncome": 57.0}]}
    r = sec_facts.fill(st, GAAP)["inc_a"][0]
    assert r["revenue"] == 182 and r["epsDiluted"] == 20.02 and "ebitda" not in r


def test_the_latest_filing_wins_and_an_eps_from_before_a_split_stays_empty():
    row = lambda: {"currency": "USD", "inc_a": [{"date": "2025-09-30", "netIncome": 1.0}]}  # noqa: E731
    assert sec_facts.fill(row(), GAAP)["inc_a"][0]["epsDiluted"] == 7.46
    assert "epsDiluted" not in sec_facts.fill(row(), GAAP, ["2026-12-01"])["inc_a"][0]


def test_a_stray_period_with_no_result_is_dropped_and_no_facts_is_fine():
    st = {"currency": "USD", "inc_a": [{"date": "2022-09-30", "interestExpense": 1.0}, {"date": "2023-09-30", "netIncome": 2.0}]}
    assert [r["date"] for r in sec_facts.fill(st, {})["inc_a"]] == ["2023-09-30"]


def test_the_ticker_page_fills_the_free_statements(monkeypatch):
    import server
    for k in ("FMP_API_KEY", "SN_API_KEY", "DATA_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    empty = {k: [] for k in ("inc_q", "bs_a", "bs_q", "cf_a", "cf_q")}
    monkeypatch.setattr(server.freefeed, "statements", lambda s: dict(empty, currency="USD", inc_a=[{"date": "2025-12-31", "costOfRevenue": 6.0, "grossProfit": 4.0, "netIncome": 1.0}]))
    monkeypatch.setattr(server.freefeed, "splits", lambda s: [])
    monkeypatch.setattr(server.freefeed, "dividends", lambda s: [])
    monkeypatch.setattr(server.freefeed, "estimates", lambda s: [])
    monkeypatch.setattr(server.sec_facts, "read", lambda s: GAAP)
    row = server.build_fin("TEST")["inc_a"][0]
    assert row["revenue"] == 10.0 and row["epsDiluted"] == 20.02
