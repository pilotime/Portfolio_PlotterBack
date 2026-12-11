#!/usr/bin/env python3
"""Refresh the price data embedded in portfolio-plotter.html.

Usage:
  python3 refresh_prices.py GOOG AAPL BRK.B          # add/update these tickers, keep the rest
  python3 refresh_prices.py --refresh-all            # re-pull every ticker already in the page
  python3 refresh_prices.py --years 10 GOOG          # longer history (default 5)
  python3 refresh_prices.py --replace SPY AWSHX      # start over with only these tickers

Data: weekly adjusted close from Yahoo Finance's chart endpoint (dividends and
distributions reinvested). Standard library only; needs normal internet access.
"""
import argparse, json, re, sys, time, urllib.request, urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HTML = Path(__file__).with_name("portfolio-plotter.html")
START, END = "/*PRELOAD_START*/const PRELOAD=", ";/*PRELOAD_END*/"
UA = {"User-Agent": "Mozilla/5.0"}


def week_monday(ts: int) -> str:
    d = datetime.fromtimestamp(ts, tz=timezone.utc).date()
    return (d - timedelta(days=d.weekday())).isoformat()


def fetch_weekly(ticker: str, years: int) -> dict:
    sym = ticker.replace(".", "-")
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
           f"?range={years}y&interval=1wk&events=div")
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                j = json.load(r)
            res = j["chart"]["result"][0]
            adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") \
                or res["indicators"]["quote"][0]["close"]
            out = {}
            for ts, px in zip(res["timestamp"], adj):
                if px is not None and px > 0:
                    out[week_monday(ts)] = round(px, 4)   # last bar of a week wins
            if len(out) < 2:
                raise ValueError("fewer than 2 data points")
            return out
        except (urllib.error.URLError, KeyError, ValueError, TypeError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{ticker}: {last}")


def load_preload(html: str) -> dict:
    i = html.index(START) + len(START)
    j = html.index(END, i)
    return json.loads(html[i:j])


def merge(existing: dict, new: dict) -> dict:
    """existing: {'dates': [...], TICK: [...], 'meta': {...}}; new: {TICK: {date: px}}."""
    series = {}
    for t, vals in existing.items():
        if t in ("dates", "meta"):
            continue
        series[t] = {d: v for d, v in zip(existing["dates"], vals) if v is not None}
    series.update(new)
    dates = sorted({d for m in series.values() for d in m})
    out = {"meta": {"asof": date.today().isoformat()}, "dates": dates}
    for t, m in series.items():
        out[t] = [m.get(d) for d in dates]
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tickers", nargs="*")
    ap.add_argument("--years", type=int, default=5)
    ap.add_argument("--refresh-all", action="store_true")
    ap.add_argument("--replace", action="store_true")
    a = ap.parse_args()

    html = HTML.read_text()
    existing = {"dates": []} if a.replace else load_preload(html)
    want = [t.upper() for t in a.tickers]
    if a.refresh_all:
        want += [t for t in existing if t not in ("dates", "meta") and t not in want]
    if not want:
        ap.error("give at least one ticker, or --refresh-all")

    new, failed = {}, []
    for t in want:
        try:
            new[t] = fetch_weekly(t, a.years)
            print(f"  {t}: {len(new[t])} weeks, {min(new[t])} -> {max(new[t])}")
        except RuntimeError as e:
            failed.append(t); print(f"  FAILED {e}", file=sys.stderr)
        time.sleep(0.3)
    if not new:
        sys.exit("nothing fetched; page left unchanged")

    merged = merge(existing, new)
    blob = json.dumps(merged, separators=(",", ":"))
    i = html.index(START) + len(START)
    j = html.index(END, i)
    HTML.write_text(html[:i] + blob + html[j:])
    n = len([k for k in merged if k not in ("dates", "meta")])
    print(f"Updated {HTML.name}: {n} tickers, {len(merged['dates'])} weekly dates.")
    if failed:
        print("Not loaded:", ", ".join(failed), file=sys.stderr)


if __name__ == "__main__":
    main()
