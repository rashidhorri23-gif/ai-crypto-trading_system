# Binance Futures Top 10 Copy Trader Monitor

This module observes public Binance Futures Copy Trading portfolio data through Kopyon. It does not connect to a Binance account and never places trades.

## Required GitHub Actions secrets

Add these repository secrets:

- `KOPYON_API_KEY`: API key from the Kopyon console.
- `TELEGRAM_BOT_TOKEN`: token for the existing Telegram bot.
- `TELEGRAM_CHAT_ID`: destination chat ID.

Never commit API keys or paste them into source files.

## Free-plan polling budget

The workflow runs hourly. Each run makes two leaderboard requests (30D and 90D), each requesting the maximum supported 20 rows per page, and up to ten open-position requests. The top-ten screen is therefore drawn from the first 20 Sharpe-ranked portfolios in each period. In addition, the monitor checks each selected trader's profile and the first page (up to 20 rows) of closed/partially closed position history once per UTC day. At the full ten-trader limit, the estimate is 8,640 hourly requests plus 600 daily profile/history diagnostics, 150 additional history-page requests (one extra page for five rotating traders per UTC day), and 300 performance requests (7D, 30D and 90D for ten traders every three days) = 9,690 requests per 30-day month, excluding retries and manual forced diagnostic runs. This is below the published 10,000-request free allowance, with approximately 310 requests of headroom. Avoid repeated manual runs; retries or provider-side changes can consume the remaining headroom.

The workflow intentionally does not use the paid WebSocket stream. Position changes are detected by comparing hourly public snapshots, so alerts are delayed and are not execution-time notifications.

## Trader selection

The monitor blends 30D leaderboard rank (60%) and 90D leaderboard rank (40%), both sorted by Sharpe ratio. It excludes candidates with non-positive Sharpe, maximum drawdown above 50%, or non-positive copier PnL when that field is supplied. The resulting top ten are selected from the available public leaderboard data. This is a transparent screening heuristic, not a guarantee of skill or future performance.

## Alert behavior

- First run creates a baseline and sends no position-open alerts.
- Later runs report newly observed positions, size increases, size reductions, and positions absent from a visible snapshot.
- If a portfolio reports `hidden: true`, the monitor does not interpret an empty position list as closures.
- Once per UTC day, the monitor requests `traderProfile` and the newest page of `positionHistory` for each selected trader. It reports `sourceDetails.positionsShared`, portfolio status/market type, history visibility, fetched-row count, total rows, pagination availability, status counts, and available PnL fields by currency. Position-history records feed analytics; they do not each generate a separate Telegram alert. Because each scheduled run polls one selected trader, the daily refresh is tracked per trader and occurs when that trader's polling turn arrives. A failed history request remains due and is retried on a later poll; the global diagnostics date advances only after every currently selected trader has a successful history refresh for that UTC day.
- Position history always fetches the newest page (up to 20 rows) for each selected trader once per UTC day. To bound API usage, one additional page is fetched for five rotating selected traders per day. The opaque `nextCursor` is persisted per trader and used to continue older-page collection on that trader's next scheduled backfill day; page results are deduplicated by `positionId`. This rotation adds at most five requests per UTC day at the ten-trader limit. Unique observed positions are accumulated in `Data/Signals/binance_copy_trader_analytics.json`; the 7D/30D/90D trade-level statistics remain explicitly marked `PARTIAL_INCREMENTAL_SAMPLE` and must not be interpreted as a complete history.
- The analytics database stores Kopyon `performance` endpoint snapshots for 7D, 30D and 90D, refreshed every three days. The response period is checked against the requested period before it is stored. It records ROI, PnL, copier PnL, max drawdown, win rate, wins, trades and Sharpe ratio, plus cross-horizon profitability consistency.
- Performance refresh attempts and fully successful refreshes are tracked separately. A partial failure does not overwrite the last successful refresh date; the attempt date prevents repeated hourly retries from exhausting the free API quota. Failed periods are retried at the next three-day refresh or by a manual diagnostic run.
- Trade-level sample statistics are grouped by PnL currency and include closed-trade count, win rate, gross PnL, average winning gross PnL, average losing gross PnL and gross profit factor. Binance's position-history data does not provide complete fee/funding data, so these trade-level figures are gross, not net.
- A history/profile failure is recorded in diagnostics and retried on the next UTC day; a performance failure is recorded and retried at the next scheduled three-day refresh or on a manual `workflow_dispatch` run.
- If a provider read fails, the workflow fails rather than treating missing open-position data as a flat portfolio.

## Enablement and operation

1. Create a free API key in the [Kopyon console](https://console.kopyon.com/).
2. Add the three GitHub Actions secrets listed above.
3. Merge the reviewed and tested pull request into `main`.
4. Open **Actions → Binance Futures Top 10 Trader Monitor → Run workflow** and select `main` for a controlled first live run. The first successful run establishes a baseline and sends no position alerts.
5. Inspect the workflow log and verify the selected traders, performance snapshots, portfolio visibility and Telegram configuration.
6. After verification, the hourly schedule continues automatically on `main`. Pull-request runs execute tests only; the live monitor job is restricted to `main`.

Do not select a feature branch for a live run: the monitor job intentionally skips non-`main` refs. The workflow is scheduled hourly to stay within the free API request budget. For faster alerts, a paid Stream/Webhook plan and a persistent runtime would be required.
