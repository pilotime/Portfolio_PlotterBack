#!/usr/bin/env python3
"""Refresh the price data embedded in portfolio-plotter.html.

Usage:
  python3 refresh_prices.py GOOG AAPL BRK.B          # add/update these tickers, keep the rest
  python3 refresh_prices.py --refresh-all            # re-pull every ticker already in the page
  python3 refresh_prices.py --years 10 GOOG          # longer history (default 5)
  python3 refresh_prices.py --replace SPY AWSHX      # start over with only these tickers
  python3 refresh_prices.py --check                  # check the stored data, fetch nothing
  python3 refresh_prices.py --source tiingo GOOG     # force one source (yahoo, tiingo, auto)

Data: daily adjusted closes (dividends and capital-gains distributions reinvested),
turned into weekly bars keyed to each week's Monday (the value is the last trading
day's close that week). The current week is left out until it has closed.

Sources: Yahoo Finance's chart endpoint (no key), with Tiingo as a fallback when the
TIINGO_API_KEY environment variable is set. Standard library only.

Exit status: 0 when every ticker loaded, 1 when any failed (the ones that loaded are
still written to the page). Data-check warnings never change the exit status.
"""
import argparse, http.client, json, os, statistics, sys, time, urllib.parse, urllib.request, urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HTML = Path(__file__).with_name("portfolio-plotter.html")
START, END = "/*PRELOAD_START*/const PRELOAD=", ";/*PRELOAD_END*/"
UA = {"User-Agent": "Mozilla/5.0"}

MOVE_LIMIT = 0.15        # flag week-over-week moves larger than this
GAP_WEEKS = 2            # flag more than this many missing weeks in a row
STALE_DAYS = 14          # flag a last weekly date (a Monday) older than this
RATIO_SPREAD = 0.005     # flag a re-pull whose new/old ratio varies more than this


class FetchError(Exception):
    pass


# ---------------------------------------------------------------- fetching
def http_json(url, headers=None, tries=3, sleep=time.sleep):
    """GET url and parse JSON; retry on network errors, 429 and 5xx."""
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            last = e
            if e.code != 429 and e.code < 500:
                break                                    # 404 and friends: retrying won't help
            wait = e.headers.get("Retry-After") if e.headers else None
            sleep(float(wait) if wait and wait.isdigit() else 2.0 * (attempt + 1))
        except (OSError, http.client.HTTPException, ValueError) as e:   # URLError, resets, timeouts, bad JSON
            last = e
            sleep(2.0 * (attempt + 1))
    raise FetchError(str(last))


def fetch_yahoo(ticker, start, today):
    sym = ticker.replace(".", "-")
    p1 = int(datetime.combine(start, datetime.min.time(), timezone.utc).timestamp())
    p2 = int(datetime.combine(today + timedelta(days=1), datetime.min.time(), timezone.utc).timestamp())
    q = urllib.parse.urlencode({"period1": p1, "period2": p2, "interval": "1d",
                                "events": "div,splits,capitalGains", "includePrePost": "false"})
    last = None
    for host in ("query1", "query2"):
        try:
            j = http_json(f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?{q}")
            return parse_yahoo(j)
        except FetchError as e:
            last = e
    raise FetchError(f"yahoo: {last}")


def parse_yahoo(j):
    try:
        res = j["chart"]["result"][0]
        off = int(res.get("meta", {}).get("gmtoffset") or 0)
        ind = res["indicators"]
        adj = (ind.get("adjclose") or [{}])[0].get("adjclose")
        if not adj:
            raise FetchError("yahoo: no adjusted close in response")
        out = {}
        for ts, px in zip(res["timestamp"], adj):
            if px is not None and px > 0:
                d = datetime.fromtimestamp(ts + off, tz=timezone.utc).date()
                out[d.isoformat()] = float(px)
        return out
    except (KeyError, IndexError, TypeError) as e:
        err = (j.get("chart") or {}).get("error") if isinstance(j, dict) else None
        raise FetchError(f"yahoo: {err.get('description') if err else 'unexpected response'} ({e!r})")


def fetch_tiingo(ticker, start, today):
    key = os.environ.get("TIINGO_API_KEY")
    if not key:
        raise FetchError("tiingo: TIINGO_API_KEY not set")
    sym = ticker.replace(".", "-")
    q = urllib.parse.urlencode({"startDate": start.isoformat(), "endDate": today.isoformat()})
    j = http_json(f"https://api.tiingo.com/tiingo/daily/{sym}/prices?{q}",
                  headers={"Authorization": f"Token {key}", "Content-Type": "application/json"})
    return parse_tiingo(j)


def parse_tiingo(j):
    if not isinstance(j, list):
        raise FetchError(f"tiingo: {j.get('detail') if isinstance(j, dict) else 'unexpected response'}")
    out = {}
    for row in j:
        px = row.get("adjClose")
        if px is not None and px > 0:
            out[row["date"][:10]] = float(px)
    return out


SOURCES = {"yahoo": fetch_yahoo, "tiingo": fetch_tiingo}


def fetch_daily(ticker, start, today, source="auto"):
    """Return ({iso_date: adj_close}, source_name). 'auto' tries Yahoo, then Tiingo if keyed."""
    order = [source] if source != "auto" else ["yahoo"] + (["tiingo"] if os.environ.get("TIINGO_API_KEY") else [])
    errors = []
    for name in order:
        try:
            daily = SOURCES[name](ticker, start, today)
            if len(daily) < 2:
                raise FetchError(f"{name}: fewer than 2 prices")
            return daily, name
        except FetchError as e:
            errors.append(str(e))
    raise FetchError("; ".join(errors))


# ---------------------------------------------------------------- weekly bars
def monday(d):
    return d - timedelta(days=d.weekday())


def to_weekly(daily, today):
    """{iso_date: px} -> {monday_iso: last px of that week}, completed weeks only."""
    out = {}
    for ds in sorted(daily):
        m = monday(date.fromisoformat(ds))
        if m + timedelta(days=5) <= today:               # week has closed (Saturday or later)
            out[m.isoformat()] = round(daily[ds], 4)
    return out


# ---------------------------------------------------------------- merging
def series_of(preload):
    return {t: {d: v for d, v in zip(preload["dates"], vals) if v is not None}
            for t, vals in preload.items() if t not in ("dates", "meta")}


def splice(old, new):
    """Join a fresh pull onto stored history for one ticker.

    Adjusted closes are back-adjusted, so a distribution since the last pull rescales
    every earlier value. Older stored dates are rescaled by the median new/old ratio
    on the overlap so the join has no step. Returns (series, note or None).
    """
    if not old:
        return dict(new), None
    first = min(new)
    overlap = sorted(set(old) & set(new))
    older = {d: v for d, v in old.items() if d < first}
    if not overlap:
        if older:
            return dict(new), f"no overlap with stored data; {len(older)} older weeks dropped"
        return dict(new), None
    # A distribution rescales all history by one factor; anything else shows up as spread.
    ratios = {d: new[d] / old[d] for d in overlap}
    r = statistics.median(ratios.values())
    out = {d: round(v * r, 4) for d, v in older.items()}
    out.update(new)
    worst = max(ratios, key=lambda d: abs(ratios[d] / r - 1))
    spread = (max(ratios.values()) - min(ratios.values())) / r
    note = None
    if spread > RATIO_SPREAD:
        note = (f"re-pull disagrees with stored data by up to {spread:.1%} "
                f"(largest on {worst}: stored {old[worst]}, new {new[worst]}); new values kept")
        if older:
            note += f", {len(older)} older weeks rescaled by {r:.4f}"
    return out, note


def merge(existing, new, today, sources=None):
    """existing: {'dates', 'meta', TICK: [...]}; new: {TICK: {date: px}}. Returns (preload, notes)."""
    series, notes = series_of(existing), {}
    for t, s in new.items():
        series[t], note = splice(series.get(t, {}), s)
        if note:
            notes[t] = note
    meta = dict(existing.get("meta") or {})
    meta["asof"] = today.isoformat()
    srcs = {k: v for k, v in (meta.get("sources") or {}).items() if k in series}
    srcs.update(sources or {})
    if srcs:
        meta["sources"] = srcs
    dates = sorted({d for m in series.values() for d in m})
    out = {"meta": meta, "dates": dates}
    for t, m in series.items():
        out[t] = [m.get(d) for d in dates]
    return out, notes


# ---------------------------------------------------------------- checks
def check_series(s, today):
    """Return a list of warnings for one weekly series {monday_iso: px}."""
    warns, ds = [], sorted(s)
    if not ds:
        return ["no data"]
    for a, b in zip(ds, ds[1:]):
        gap = (date.fromisoformat(b) - date.fromisoformat(a)).days // 7 - 1
        if gap > GAP_WEEKS:
            warns.append(f"{gap} weeks missing between {a} and {b}")
        mv = s[b] / s[a] - 1
        if abs(mv) > MOVE_LIMIT:
            warns.append(f"week of {b}: {mv:+.1%} ({s[a]} -> {s[b]})")
    age = (today - date.fromisoformat(ds[-1])).days
    if age > STALE_DAYS:
        warns.append(f"latest week is {ds[-1]} ({age} days old)")
    return warns


def report(preload, today, notes=None, failed=None, only=None):
    """Build a plain-text/markdown report of warnings; returns (text, n_warnings)."""
    lines, n = [], 0
    for t, s in series_of(preload).items():
        if only and t not in only:
            continue
        ws = check_series(s, today) + ([notes[t]] if notes and t in notes else [])
        n += len(ws)
        lines += [f"- {t}: {w}" for w in ws]
    for t, why in (failed or {}).items():
        lines.append(f"- {t}: FAILED, not updated ({why})")
    head = "Data check: nothing unusual." if not lines else f"Data check: {len(lines)} item(s) to look at."
    return "\n".join([head] + lines), n


def write_summary(text):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write("## Price refresh\n\n" + text + "\n")


# ---------------------------------------------------------------- page I/O
def load_preload(html):
    i = html.index(START) + len(START)
    j = html.index(END, i)
    return json.loads(html[i:j])


def store_preload(html, preload):
    i = html.index(START) + len(START)
    j = html.index(END, i)
    return html[:i] + json.dumps(preload, separators=(",", ":")) + html[j:]


# ---------------------------------------------------------------- main
def main(argv=None, today=None, html_path=None, sleep=time.sleep):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tickers", nargs="*")
    ap.add_argument("--years", type=int, default=5)
    ap.add_argument("--refresh-all", action="store_true")
    ap.add_argument("--replace", action="store_true")
    ap.add_argument("--check", action="store_true", help="check stored data only; fetch nothing")
    ap.add_argument("--source", choices=["auto", "yahoo", "tiingo"], default="auto")
    a = ap.parse_args(argv)
    today = today or datetime.now(timezone.utc).date()
    path = Path(html_path or HTML)
    html = path.read_text()

    if a.check:
        text, _ = report(load_preload(html), today)
        print(text)
        write_summary(text)
        return 0

    existing = {"dates": [], "meta": {}} if a.replace else load_preload(html)
    stored = series_of(existing)
    want = []
    for t in [x.upper() for x in a.tickers] + (list(stored) if a.refresh_all else []):
        if t not in want:
            want.append(t)
    if not want:
        ap.error("give at least one ticker, or --refresh-all")

    default_start = today - timedelta(days=round(365.25 * a.years))
    new, srcs, failed = {}, {}, {}
    for t in want:
        start = min([default_start] + ([date.fromisoformat(min(stored[t]))] if stored.get(t) else []))
        try:
            daily, src = fetch_daily(t, start - timedelta(days=7), today, a.source)
            weekly = to_weekly(daily, today)
            if len(weekly) < 2:
                raise FetchError("fewer than 2 completed weeks")
            new[t], srcs[t] = weekly, src
            print(f"  {t}: {len(weekly)} weeks, {min(weekly)} -> {max(weekly)} ({src})")
        except FetchError as e:
            failed[t] = str(e)
            print(f"  FAILED {t}: {e}", file=sys.stderr)
        sleep(0.3)

    if new:
        merged, notes = merge(existing, new, today, srcs)
        path.write_text(store_preload(html, merged))
        n = len(series_of(merged))
        print(f"Updated {path.name}: {n} tickers, {len(merged['dates'])} weekly dates.")
    else:
        merged, notes = existing, {}
        print("Nothing fetched; page left unchanged.", file=sys.stderr)

    text, _ = report(merged, today, notes, failed, only=set(new) | set(failed))
    print(text)
    write_summary(text)
    if failed:
        print("Not loaded:", ", ".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
