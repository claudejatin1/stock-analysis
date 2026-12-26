# MarketLab

**Your Market. Your Data. Your Strategy.**

A research and backtesting terminal for NSE and BSE stocks, indices, futures and options. It uses the official Groww Trading API for data and the Vela chart from [trading-portal](https://github.com/claudejatin1/trading-portal).

## Start

You need:

- Python 3.11, 3.12, 3.13 or 3.14, 64-bit. Python 3.15 does not work yet, because Groww's SDK needs a pandas version that has no package for it.
- Node.js 20 or newer.

Try it with sample data, no account needed.

**Windows (PowerShell)**

```powershell
git clone https://github.com/claudejatin1/stock-analysis
cd stock-analysis
.\start.bat --demo
```

**macOS and Linux**

```bash
git clone https://github.com/claudejatin1/stock-analysis
cd stock-analysis
./start.sh --demo
```

The first start downloads packages and builds the interface, which takes a few minutes. It prints each step. When it says **MarketLab is ready**, open http://127.0.0.1:8000 and keep the terminal open. Ctrl+C stops it.

If a step fails, its last lines say why. Run the same command again after fixing it.

### With your Groww account

You need an active [Groww Trading API](https://groww.in/trade-api) subscription. Without it, sign-in and holdings work, but Groww refuses every price and candle request, and MarketLab says so.

1. Copy `.env.example` to `.env`.
2. Fill in **one** pair from Groww's [API keys page](https://groww.in/trade-api/api-keys):
   - `GROWW_API_KEY` and `GROWW_API_SECRET`. Groww wants this kind of key approved on that page every day.
   - `GROWW_TOTP_TOKEN` and `GROWW_TOTP_SECRET`. No daily approval.
3. Run `./start.sh`, or `.\start.bat` on Windows. If sign-in fails, the bar at the top says why, and **Connect** tries again.

To use the system keychain instead of a file, run `PYTHONPATH=backend .venv/bin/python -m marketlab.credentials set`.

Keys stay in the Python server. The browser only learns whether each one is set.

## What each screen does

| Screen | What you can do |
|---|---|
| Dashboard | Indices, market breadth, gainers, losers, most active, paper account, recent alerts |
| Markets | Browse every instrument, pick futures and options contracts, favourites, recent |
| Watchlists | Several lists with live prices, reorder, import and export |
| Charting | Vela chart: 12 timeframes, 6 chart types, indicators, drawings, 1/2/4 charts with linked crosshair, Pine Script, depth, trading panel |
| Scanner | Any combination of price, volume and indicator conditions over a list |
| Options | Chain with OI, volume and estimated Greeks, OI by strike, payoff of multi-leg strategies, Greeks calculator |
| Strategy Builder | Entry and exit rules with AND/OR groups, stops, targets, trailing stops, sizing, session. 9 templates |
| Backtesting | Single and portfolio tests, options on real contract candles, optimisation, out-of-sample, walk-forward, sensitivity, Monte Carlo |
| Research | Returns, volatility, trend, levels, drawdown, beta, comparison, correlation |
| Portfolio | Paper trading, and your Groww holdings, positions, orders and margin |
| Alerts | Price, indicator and OI alerts with sound and browser notifications |
| Data Manager | Bulk download, stored datasets, integrity checks, CSV import and export, backup |
| Settings | Connection, defaults, costs and charge rates, API diagnostics |

## How prices are labelled

| Label | Meaning |
|---|---|
| LIVE | A tick from Groww's feed in the last few seconds |
| DELAYED | A real price, but older than that or read from a snapshot |
| HISTORICAL | The market is closed; this is the last price |
| DISCONNECTED | The feed is down |
| SIMULATED | Demo mode. Nothing on the screen is real |

Demo data is stored separately from Groww data and the two never mix. If Groww is unreachable, MarketLab says so; it never falls back to sample data by itself.

## How a backtest works

- A signal is read when a candle closes and filled at the **next candle's open**, plus slippage.
- If one candle touches both the stop and the target, the stop counts first. You can change that rule.
- A gap through a stop fills at the open, not at the stop.
- Charges use Groww's published rates, read on 26 December 2026, with the STT rate of each trade's own date. Change any rate in Settings.
- Options tests use the candles of the contracts themselves. A day whose contract has no candles is skipped and listed with the reason.

Known limits, also shown with each result:

- Scans and tests over "NIFTY 50" use today's members. Groww gives no past membership, so long tests over the list have survivorship bias.
- Groww gives no lot sizes for expired contracts. Today's lot size is used.
- STT before 1 October 2024 comes from general sources and was not checked against an official page. Other rates use today's values for all dates.
- Margin is an estimate you can set. SPAN margins of past days are not available.
- The holiday calendar covers 2026 and 2027. In earlier years a missing day may be a holiday.
- Groww's history starts in 2020.

Backtests describe the past. They do not predict results.

## Real orders are off

MarketLab trades on paper. To let it send a real order you must do all of this:

1. Set `MARKETLAB_ENABLE_TRADING=true` in `.env` and restart.
2. Type `ENABLE REAL TRADING` in Settings. This lasts until the server stops.
3. Review each order and confirm it within 60 seconds.

Strategies, alerts and backtests have no path to a real order. **Stop real orders** in the top bar turns it off at once.

## Development

```bash
./start.sh --demo --dev                       # interface with hot reload on http://localhost:5173
.venv/bin/pip install -r backend/requirements-dev.txt
cd backend && ../.venv/bin/python -m pytest -q && ../.venv/bin/ruff check .
cd frontend && npm run build                  # type check and build
npm i --no-save playwright && npm run test:ui # every screen at 3 sizes, against a running demo
```

```
backend/marketlab/
  broker/        groww.py (official SDK), demo.py (simulated market), ratelimit.py
  history.py     chunked download, validation, storage     feed.py       live feed and WebSocket fan-out
  indicators.py  indicator maths                           strategy.py   rules and templates
  backtest/      engine, metrics, optimisation, options    options.py    chain, OI, payoff
  paper.py, account.py, alerts.py, scanner.py, research.py, api/
frontend/src/
  views/         one file per screen, loaded when opened
  chart/         Vela setup, data provider, overlays       core/         shell, socket, tables, charts
frontend/vendor/ Vela, vela-pinets and PineTS, from trading-portal
docs/PROGRESS.md what is built and what is not
```

Indicator values are tested against Vela's own TypeScript implementation. `npm run fixture` regenerates those reference values.

## Deployment

See [docs/DEPLOY.md](docs/DEPLOY.md). The server refuses to listen beyond your computer without `MARKETLAB_APP_PASSWORD`.

## Licence

AGPL-3.0, because the chart's Pine Script engine (PineTS and vela-pinets) is AGPL-3.0. If you let others use a changed copy over a network, you must offer them its source. Vela itself is Apache-2.0. See [frontend/vendor/README.md](frontend/vendor/README.md).
