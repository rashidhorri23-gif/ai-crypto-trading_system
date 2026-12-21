# Turtle Trading - 10 Asset Paper Test

This experiment is isolated on branch `experiment/turtle-10-assets-30d`.

## Strategy rules
- Daily UTC candles.
- Long entry when the daily close is above the prior 20 completed daily highs.
- Short entry when the daily close is below the prior 20 completed daily lows.
- Initial protective stop is fixed at 2 x Wilder ATR(20) from the entry fill.
- Long exit when the daily close is below the prior 10 completed daily lows.
- Short exit when the daily close is above the prior 10 completed daily highs.
- No fixed take-profit, no indicator filters, no SMC, no news, no copy-trader signals, and no pyramiding.

Signals are evaluated after a completed daily candle and filled at the next daily open. The 10 USDT linear perpetual swaps with the highest estimated 24-hour USDT turnover are selected once at initialization and then kept fixed for the full test.

## Paper-account assumptions (not strategy signals)
- Starting account: 10,000 USDT.
- Equal fixed allocation: 1,000 USDT notional per asset.
- 1x exposure; no borrowed leverage.
- Fee: 0.05% per side.
- Slippage: 0.02% per side.
- One position maximum per asset.
- No real orders are submitted.

## Runtime
The workflow runs once daily at 00:20 UTC and also supports manual dispatch. The first successful run initializes the 30-day clock and the asset universe. State and CSV ledgers are committed only to the experiment branch. At the end of 30 days, any open positions are marked closed at the latest available price for final account valuation.

## Output files
- `Data/Turtle/state.json`: persistent strategy state and selected universe.
- `Data/Turtle/trades.csv`: closed-trade ledger.
- `Data/Turtle/daily_equity.csv`: daily equity snapshots.
- `Data/Turtle/summary.json`: latest performance summary.
