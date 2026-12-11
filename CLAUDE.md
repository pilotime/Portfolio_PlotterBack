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
`refresh_prices.py` pulls weekly adjusted closes from Yahoo Finance (standard library
only; needs normal internet access) and rewrites the `PRELOAD` block in place:

    python3 refresh_prices.py GOOG AAPL BRK.B     # add or update tickers
    python3 refresh_prices.py --refresh-all       # re-pull every ticker already loaded
    python3 refresh_prices.py --years 10 GOOG     # longer history (default 5)
    python3 refresh_prices.py --replace SPY AWSHX # start over with only these

Weeks are snapped to Monday so all tickers share the same dates. The final bar is the
current, in-progress week, so spot-check the latest point after a refresh.

## When asked to "pull data for my portfolios"
1. Collect every ticker used in the portfolios (ask the user if they are not in the page).
2. Run `refresh_prices.py` for any ticker not already in `PRELOAD`.
3. Open `portfolio-plotter.html` and confirm the "No price data" box is empty.
Tell the user which tickers failed to load (Yahoo uses `-` for share classes, e.g. BRK-B;
the script converts `.` to `-` automatically).

Adjusted close includes reinvested dividends and distributions, which matters for mutual
funds and income holdings. Do not swap in unadjusted closes without saying so.
