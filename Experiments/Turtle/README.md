# Turtle Trading - 50 Crypto Asset Paper Test

This experiment is isolated on branch `experiment/turtle-10-assets-30d`.

## Strategy rules
- Daily UTC candles.
- Long entry when the daily high reaches the prior 20 completed daily highs (Donchian breakout stop).
- Short entry when the daily low reaches the prior 20 completed daily lows (Donchian breakout stop).
- Initial protective stop is fixed at 2 x Wilder ATR(20) from the entry fill.
- Long exit when the daily low reaches the prior 10 completed daily lows.
- Short exit when the daily high reaches the prior 10 completed daily highs.
- No fixed take-profit, no indicator filters, no SMC, no news, no copy-trader signals, and no pyramiding.

Breakout and exit orders are simulated intraday from daily OHLC: fill at the channel/stop level, or at the daily open if price gaps through the level. If a single daily candle crosses both the 20-day upper and lower entry channels, that ambiguous day is skipped. When both an ATR stop and a 10-day exit are crossed in one candle, the nearer adverse threshold is assumed to trigger first. The 50 eligible USDT linear perpetual swaps with the highest estimated 24-hour USDT turnover are selected once at initialization and then kept fixed for the full test. Eligibility requires a live matching USDT spot market for the base asset and excludes a denylist of known equity-linked tickers. The selected universe is saved in the initial state for audit.

## Paper-account assumptions (not strategy signals)
- Starting account: 10,000 USDT.
- Equal fixed allocation: 200 USDT notional per asset across 50 assets.
- 1x exposure; no borrowed leverage.
- Fee: 0.05% per side.
- Slippage: 0.02% per side.
- One position maximum per asset.
- No real orders are submitted.

## Runtime
The workflow runs once daily at 00:20 UTC and also supports manual dispatch. The first successful run initializes the 30-day clock and the 50-asset universe. The corrected universe version resets the invalid preliminary 10-asset run and its ledgers before initialization. State and CSV ledgers are committed only to the experiment branch. At the end of 30 days, any open positions are marked closed at the latest available price for final account valuation.

## Output files
- `Data/Turtle/state.json`: persistent strategy state and selected universe.
- `Data/Turtle/trades.csv`: closed-trade ledger.
- `Data/Turtle/daily_equity.csv`: daily equity snapshots.
- `Data/Turtle/summary.json`: latest performance summary.
