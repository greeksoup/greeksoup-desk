"""Are the free sources behind the desk still giving what the screens need?

Each check reads one small, real answer and looks inside it, because a source can answer 200 and
still have dropped the line a screen depends on (Yahoo's statements lost total revenue and EPS in
late 2026 and nothing failed out loud). Used three ways: the button on Settings, the last lines of
`python doctor.py`, and `python sources.py`, which ends with 1 when a source is broken, so a timer
can run it. No key is used and nothing about the reader is sent.
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import requests

import freefeed
import sec_form4

OK, REST, BAD = "ok", "resting", "broken"


def _yahoo(fn):
    """A Yahoo check: while the feed rests that is what is said, not that it is broken."""
    if freefeed.resting():
        return REST, "asked for a rest after many requests; the desk asks again by itself within five minutes"
    out = fn()
    if out[0] == BAD and freefeed.resting():
        return REST, "asked for a rest after many requests; the desk asks again by itself within five minutes"
    return out


def yahoo_prices():
    def go():
        q = freefeed.quotes(["AAPL", "MSFT", "7203.T"])
        if len(q) == 3 and all(x["ltp"] and x["prev"] for x in q.values()):
            return OK, "prices come back for US and foreign names"
        return BAD, f"{len(q)} of 3 test names came back with a price"
    return _yahoo(go)


def yahoo_history():
    def go():
        rows = freefeed.chart("AAPL", "1mo", "1d")[1]
        return (OK, f"daily prices to {rows[-1]['date']}") if len(rows) > 10 else (BAD, "no price history came back")
    return _yahoo(go)


def yahoo_statements():
    def go():
        rows = freefeed.statements("AAPL").get("inc_a") or []
        last = rows[-1] if rows else {}
        gone = [n for n, k in (("cost of revenue", "costOfRevenue"), ("gross profit", "grossProfit"), ("operating income", "operatingIncome"), ("net income", "netIncome")) if last.get(k) is None]
        return (BAD, "missing from the statements: " + ", ".join(gone)) if gone else (OK, f"statements to {last['date']}")
    return _yahoo(go)


def yahoo_dates():
    def go():
        if not freefeed._auth():
            return REST, "the results-date and profile feed is not handing out sessions; asked again within ten minutes"
        s = freefeed.summary("AAPL", ["calendarEvents"])
        return (OK, "results and dividend dates come back") if s.get("calendarEvents") else (BAD, "no dates came back")
    return _yahoo(go)


def _json(url, headers=None, **params):
    r = requests.get(url, params=params, headers=headers or {"User-Agent": "Mozilla/5.0"}, timeout=12)
    r.raise_for_status()
    return r.json()


def sec_filings():
    d = _json("https://data.sec.gov/submissions/CIK0000320193.json", sec_form4.UA)["filings"]["recent"]
    return OK, f"Apple's latest filing on file is {d['filingDate'][0]}"


def sec_facts():
    d = _json("https://data.sec.gov/api/xbrl/companyconcept/CIK0000320193/us-gaap/EarningsPerShareDiluted.json", sec_form4.UA)
    return OK, f"filed figures to {max(x['end'] for x in d['units']['USD/shares'])}"


def finra():
    r = None
    for back in range(1, 8):
        day = datetime.now() - timedelta(days=back)
        if day.weekday() > 4:
            continue
        r = requests.get(f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{day:%Y%m%d}.txt", timeout=12)
        if r.status_code == 200 and "|AAPL|" in r.text:
            return OK, f"daily short volume to {day:%Y-%m-%d}"
    return BAD, f"no daily short-volume file in the last week (answered {r.status_code if r is not None else 'nothing'})"


def options():
    import options_us
    got = options_us.fetch_chain("AAPL")
    if got is options_us.REFUSED:
        return BAD, "the open-interest record refused the read"
    return (OK, f"{len(got):,} Apple contracts with open interest") if got else (BAD, "no contracts came back")


def house():
    year = datetime.now().year
    r = requests.head(f"https://disclosures-clerk.house.gov/public_disc/financial-pdfs/{year}FD.zip", timeout=12)
    return (OK, f"the {year} index is there") if r.status_code == 200 else (BAD, f"the {year} index answered {r.status_code}")


def macro():
    import fred
    rows = fred.csv("DGS10")
    return (OK, f"the ten-year Treasury yield to {rows[-1][0]}") if rows else (BAD, "the ten-year Treasury series did not come back")


def github():
    r = requests.get("https://raw.githubusercontent.com/greeksoup/greeksoup-desk/main/VERSION", timeout=12)
    return (OK, "the newest version on offer is " + r.text.split()[0]) if r.ok and r.text else (BAD, f"answered {r.status_code}")


# what the reader sees: the name, the screens it feeds, the check
CHECKS = [
    ("Prices", "every list, Desk · Book, the ticker page", yahoo_prices),
    ("Price history", "charts, Risk, Commodities", yahoo_history),
    ("Free statements", "the ticker page's statements", yahoo_statements),
    ("Results and dividend dates", "Calendar, upcoming earnings", yahoo_dates),
    ("SEC filings", "Funds, insiders, Calendar, stakes", sec_filings),
    ("SEC filed figures", "revenue and EPS on the ticker page", sec_facts),
    ("Short volume", "Short", finra),
    ("Options open interest", "Flow", options),
    ("House trades", "Capitol", house),
    ("Economic data", "Macro", macro),
    ("New versions", "the desk's own updates", github),
]
_last = {"at": 0.0, "rows": None}


def _one(c):
    name, feeds, fn = c
    t = time.time()
    try:
        state, text = fn()
    except Exception as exc:  # noqa: BLE001 - a source that fails in a new way is still a line, never a crash
        code = getattr(getattr(exc, "response", None), "status_code", None)
        state, text = BAD, f"did not answer as expected ({code or type(exc).__name__})"
    return {"name": name, "feeds": feeds, "state": state, "text": text, "seconds": round(time.time() - t, 1)}


def check(max_age=300):
    """All the checks at once; the last result again inside max_age, so the button cannot hammer anyone."""
    if _last["rows"] and time.time() - _last["at"] < max_age:
        return dict(_last)
    with ThreadPoolExecutor(max_workers=6) as ex:
        rows = list(ex.map(_one, CHECKS))
    _last.update(at=time.time(), rows=rows)
    return dict(_last)


if __name__ == "__main__":
    out = check(0)["rows"]
    if "--json" in sys.argv:
        print(json.dumps(out))
    else:
        for x in out:
            print(f"[{x['state']:<8}] {x['name']}: {x['text']} ({x['seconds']}s)")
    sys.exit(1 if any(x["state"] == BAD for x in out) else 0)
