# Progress

| Phase | State |
|---|---|
| 1 Foundation: backend, Groww sign-in, instruments, diagnostics | Built, tested |
| 2 Market data: live feed, history, downloader, storage | Built, tested |
| 3 Charting: Vela, timeframes, indicators, drawings, live candles | Built, tested |
| 4 Analysis: dashboard, watchlists, scanner, research, options, Greeks | Built, tested |
| 5 Strategy builder: conditions, templates | Built, tested |
| 6 Backtesting: engine, metrics, optimisation, options | Built, tested |
| 7 Portfolio, alerts, paper trading | Built, tested |
| 8 Mobile, tests, docs, deployment | Built, tested |

"Tested" means the automated tests and the demo market. 

Checked against a real Groww account on 26 December 2026, read-only:

| Part | Result |
|---|---|
| Sign-in with API key and secret | Works |
| Instrument list | Works, 109,048 instruments |
| Holdings, positions, orders, margin | Groww answers |
| Prices, candles, expiries, option chain | Not checked. Groww refused them: the key had no market data access |
| Live feed | Not checked. The build machine could not reach the feed server |

## Not built

- Email alerts (the spec marks them as a later version).
- Redis. One process serves the feed, so there is nothing to share yet.
- Changing an order already in Groww. You can place and cancel.
- News, company accounts and analyst estimates. Groww's API has none, so none are shown.

## Decisions

- **Chart:** Vela from trading-portal, as asked. It was usable, so the Lightweight Charts fallback was not needed.
- **Live is the default mode.** Demo mode is a choice and never a fallback.
- **History of past NIFTY 50 members, past lot sizes and past margins** is not available from Groww. The README lists what that means for results.
