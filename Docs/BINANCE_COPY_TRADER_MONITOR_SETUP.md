# Binance Futures Copy Trader Monitor

This module observes public Binance Futures Copy Trading portfolio data through Kopyon. It does not connect to a Binance account and never places trades.

## Required GitHub Actions secrets

Add these repository secrets:

- `KOPYON_API_KEY`: API key from the Kopyon console.
- `TELEGRAM_BOT_TOKEN`: token for the existing Telegram bot.
- `TELEGRAM_CHAT_ID`: destination chat ID.

Never commit API keys or paste them into source files.

## API usage and polling

The workflow is scheduled every 10 minutes. Each run requests the 30D and 90D leaderboards (20 rows each) and polls one selected trader's open-position snapshot. Selected traders are rotated between runs. Profile/history diagnostics are refreshed once per UTC day per selected trader; one additional history page is fetched for five rotating selected traders per day. Performance snapshots (7D, 30D, 90D) refresh every three days.

At the full ten-trader limit, the nominal monthly request estimate is approximately 6,810 requests: 4,320 position snapshots, 1,440 hourly leaderboard requests, up to 600 daily profile/history diagnostics, 150 extra history pages, and 300 performance requests. This estimate excludes retries, schedule delays, and manual runs. Avoid repeated manual runs.

GitHub scheduled jobs can be delayed. Because one trader is polled per run, actual per-trader observation intervals can exceed ten minutes. Copy entries are therefore only accepted when the source position timestamp is verifiable and no older than 15 minutes. This intentionally rejects stale entries rather than copying at a materially different market price.

## Trader selection and copy-quality gates

The monitor blends 30D leaderboard rank (60%) and 90D leaderboard rank (40%), both sorted by Sharpe ratio. A candidate must pass all available screening rules:

- Positive Sharpe ratio and positive copier PnL when supplied.
- Maximum drawdown no greater than 25%.
- Leaderboard win rate at least 60% when supplied.
- At least 20 recent closed USDT trades with valid leverage and PnL.
- At least 60% wins and positive PnL across that recent sample.
- Gross or net profit factor at least 1.20 when the sample includes losses.
- No more than 30% of the sample may use leverage above 10x.
- A known profile marked as not sharing positions, or not ACTIVE, is not selected.

If complete net PnL is unavailable, the history gate uses gross PnL and explicitly labels that basis; fees/funding may make realized net performance lower. Unknown portfolio visibility is not proof that positions are shareable. A candidate without a known profile may be monitored once to establish visibility, but no position can be copied unless an open-position snapshot is actually visible.

A position is eligible for Paper Trading only when its leverage is known and at most 10x, its PnL currency is USDT, and its source open timestamp is valid and at most 15 minutes old. Missing timestamps, stale positions, hidden portfolios, and unsupported currencies are rejected or marked unknown, never guessed.

These filters intentionally allow fewer than ten traders, including zero. The goal is copyability and repeatable quality, not filling a quota. They are screening rules, not guarantees of future performance.

## Paper Trading

Paper Trading only; no real exchange orders are placed. Each accepted position is simulated with $100 USDT margin, the source leverage (maximum 10x), 0.05% fee per side, and 0.02% slippage per side. The monitor records entry detection delay, partial size reductions, close confirmation, net PnL, and drawdown.

## Visibility and history limitations

- If a portfolio reports `hidden: true`, the monitor does not interpret an empty position list as closures.
- Position-history records are retained for analytics and deduplicated by `positionId`; they do not each generate separate Telegram alerts.
- The 7D/30D/90D trade-level statistics are based on a partial incremental history sample and must not be interpreted as a complete history.
- Binance/Kopyon history may not provide complete fee/funding data. Gross trade-history statistics are not net returns.
- Failed provider reads are recorded as errors and are retried; missing data is never treated as a flat portfolio.

## Enablement and operation

1. Add the three GitHub Actions secrets listed above.
2. Merge reviewed and tested changes into `main`.
3. Open **Actions → Binance Futures Top 10 Trader Monitor → Run workflow** and select `main` for a controlled run.
4. Inspect the workflow log and verify selected traders, history quality, portfolio visibility, and Telegram configuration.
5. The scheduled monitor continues on `main`; pull-request runs execute tests only.

Do not select a feature branch for a live run. The monitor job intentionally skips non-`main` refs.
