"""The lines the free statements lost, for US companies: revenue, earnings per share and EBITDA.

In late 2026 Yahoo's free statements stopped carrying total revenue, EPS and EBITDA (the other
lines still come). Revenue is put back exactly where the statement itself gives it (cost of
revenue plus gross profit is revenue), and for a US company the rest is read from the company's
own filings through the SEC's public facts file, matched to the same period. Nothing is
estimated: a period the company has not filed on its own (the fourth quarter's EPS) stays empty.
"""
from datetime import date

import sec_form4

FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{}.json"
REVENUE = ("Revenues", "RevenuesNetOfInterestExpense")
CONTRACT = "RevenueFromContractWithCustomerExcludingAssessedTax"   # the whole of revenue only where no total is filed
SPAN = {"a": (340, 380), "q": (75, 120)}


def _day(s):
    return date(int(s[:4]), int(s[5:7]), int(s[8:10]))


def _filed(gaap, tag, unit, per, end):
    """(value, day filed) of `tag` for the period ending within sixteen days of `end`: the latest
    filing's number, so a restated figure wins; None when no filing gives that period."""
    want, (lo, hi), best = _day(end), SPAN[per], None
    for e in ((gaap.get(tag) or {}).get("units") or {}).get(unit) or []:
        if not e.get("start") or not e.get("end") or e.get("val") is None:
            continue
        stop = _day(e["end"])
        if abs((stop - want).days) > 16 or not lo <= (stop - _day(e["start"])).days <= hi:
            continue
        if best is None or (e.get("filed") or "") > best[1]:
            best = (e["val"], e.get("filed") or "")
    return best


def read(symbol):
    """The company's us-gaap facts, or {} for a name the SEC does not list or when it did not answer."""
    if "." in symbol and len(symbol.rsplit(".", 1)[1]) > 1:
        return {}
    cik = (sec_form4.cik_map().get(symbol.upper().replace(".", "-")) or sec_form4.cik_map().get(symbol.upper()) or (None,))[0]
    r = sec_form4._get(FACTS.format(cik)) if cik else None
    try:
        return (r.json().get("facts") or {}).get("us-gaap") or {} if r else {}
    except ValueError:
        return {}


def fill(st, gaap=None, splits=()):
    """Fill the statements in place. `gaap`: read()'s facts, or None outside the US. `splits`:
    days the shares split; an EPS filed before a later split is on the old share count, so it
    is left empty instead of shown beside figures on the new one."""
    for per in ("a", "q"):
        rows = st.get(f"inc_{per}") or []
        for row in rows:
            if row.get("revenue") is None and row.get("costOfRevenue") is not None and row.get("grossProfit") is not None:
                row["revenue"] = row["costOfRevenue"] + row["grossProfit"]
            if row.get("ebitda") is None and row.get("operatingIncome") is not None and row.get("depreciationAndAmortization") is not None:
                row["ebitda"] = row["operatingIncome"] + row["depreciationAndAmortization"]
            if not gaap or (st.get("currency") or "USD") != "USD":
                continue
            if row.get("revenue") is None:
                got = [g for g in (_filed(gaap, t, "USD", per, row["date"]) for t in REVENUE) if g]
                if not got and not any(gaap.get(t) for t in REVENUE):
                    got = [g for g in [_filed(gaap, CONTRACT, "USD", per, row["date"])] if g]
                if got:
                    row["revenue"] = got[0][0]
            for tag, key in (("EarningsPerShareBasic", "eps"), ("EarningsPerShareDiluted", "epsDiluted")):
                if row.get(key) is None:
                    g = _filed(gaap, tag, "USD/shares", per, row["date"])
                    if g and not any(s > g[1] for s in splits):
                        row[key] = g[0]
        # a period with a stray line or two and no result is not a statement (Apple's fiscal
        # 2022 came back as three interest lines and an empty column)
        st[f"inc_{per}"] = [r for r in rows if r.get("revenue") is not None or r.get("netIncome") is not None]
    return st
