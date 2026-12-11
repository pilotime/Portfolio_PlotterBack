# Portfolio vs. Benchmark Plotter

Single-file web page (`portfolio-plotter.html`, Chart.js from a CDN) that compares
several portfolios against each other and against benchmarks (SPY by default) over a
chosen period. Open it in any browser; no server or build step.

## How it works
- Holdings are entered per portfolio as shares or % of portfolio (or imported in bulk
  with Portfolio / Ticker / Amount rows). Portfolios are tick-to-include; the page
  rebases every line to 100 at the start of the chosen period.
- Prices live in the `PRELOAD` object inside the HTML, between the markers
  `/*PRELOAD_START*/` and `/*PRELOAD_END*/`: `{meta, dates, TICKER: [weekly adjusted closes]}`.
  Do not hand-edit it. A ticker with no data is listed in the page as "No price data yet"
  and left out of the charts.
- Extra prices can also be dropped into the page as CSVs (Yahoo format, or one wide
  table: Date + a column per ticker). Those are not saved.
- Saved portfolios persist in the browser's localStorage only.

## Refreshing / adding price data
**No local setup:** on GitHub, open Actions → "Refresh prices" → Run workflow. Type the
tickers (spaces or commas), or leave the box blank to refresh everything already loaded.
The workflow (`.github/workflows/refresh-prices.yml`) runs the script below and commits
the updated `portfolio-plotter.html`. It also refreshes everything every Saturday at
12:17 UTC. The run's summary page lists any data-check warnings and failed tickers.
Tickers that loaded are committed even when others failed; the run then shows as failed.
The page's "No price data yet" box links to this workflow.

**Locally:** `refresh_prices.py` (standard library only; needs normal internet access)
rewrites the `PRELOAD` block in place:

    python3 refresh_prices.py GOOG AAPL BRK.B     # add or update tickers
    python3 refresh_prices.py --refresh-all       # re-pull every ticker already loaded
    python3 refresh_prices.py --years 10 GOOG     # longer history (default 5)
    python3 refresh_prices.py --replace SPY AWSHX # start over with only these
    python3 refresh_prices.py --check             # check stored data, fetch nothing
    python3 refresh_prices.py --source tiingo X   # force a source (yahoo, tiingo, auto)

How it works:
- **Sources.** Yahoo Finance's chart endpoint (no key) first. Tiingo is the fallback
  when the `TIINGO_API_KEY` environment variable is set; in GitHub, add it as a
  repository secret with that name. Each ticker's source is stored in `meta.sources`
  and shown on the page.
- **Weekly bars.** Daily adjusted closes are turned into weekly bars keyed to each
  week's Monday, using the last trading day's close that week. The current week is
  left out until Saturday, so the last point is always a completed week.
- **Merging.** A re-pull starts at the earliest stored date. If older stored weeks lie
  outside the new pull, they are rescaled to join it without a step: adjusted closes
  shift whenever a fund pays a distribution.
- **Checks.** Week-over-week moves over ±15%, gaps of more than 2 weeks, a latest week
  more than 14 days old, and re-pulls that disagree with stored data in a way a
  distribution can't explain. Warnings never stop a run.
- **Exit status.** 1 if any ticker failed. Tickers that loaded are still written.

Tests (offline): `python3 -m unittest discover -s tests`

## When asked to "pull data for my portfolios"
1. Collect every ticker used in the portfolios (ask the user if they are not in the page).
2. Run `refresh_prices.py` for any ticker not already in `PRELOAD`. If Yahoo can't be
   reached from where you are, start the "Refresh prices" workflow with those tickers
   instead, then pull its commit.
3. Open `portfolio-plotter.html` and confirm the "No price data" box is empty.
Tell the user which tickers failed to load (Yahoo uses `-` for share classes, e.g. BRK-B;
the script converts `.` to `-` automatically).

Adjusted close includes reinvested dividends and distributions, which matters for mutual
funds and income holdings. Do not swap in unadjusted closes without saying so.
