# Turtle book rules audit
Reference: Curtis M. Faith, Way of the Turtle, appendix Original Turtle Trading Rules.
Current forward test remains unchanged. This document does not start a new experiment.

## Current implementation
- System 1 entry 20 completed daily candles, exit 10; daily OHLC simulation, not tick execution.
- ATR(20) Wilder smoothing, fixed initial stop 2N; position notional is $200 per asset, NOT ATR-based risk sizing.
- No pyramiding, no System 2, no previous-breakout filter or 55-day failsafe.
- No portfolio correlation limits; one position per symbol.
- Same-day double breakouts skipped; daily OHLC cannot determine event order.
- Intraday alerts are observations, not fills. Daily ledger is separate.
- Fees 0.05% and slippage 0.02% per side; no funding modeled.
- Current test has 50 symbols, $10,000 initial capital, 30 days, 1x notional allocation.
- Daily last_price uses completed candles, so mark-to-market is not live.

## Original rules to implement separately
System 1: 20-day breakout, 10-day exit. Skip a breakout if the previous breakout in that market would have won, regardless of direction or whether it was taken. Track hypothetical skipped breakouts; 2N adverse move before profitable 10-day exit defines a loser. A 55-day failsafe entry applies after a skipped winner.
System 2: 55-day breakout, 20-day exit; no previous-winner filter.
N: 20-day smoothed true range. One unit sized so a 1N move represents 1% of account equity; initial stop 2N. This is not the same as 1% risk at the stop.
Add one unit at each 0.5N favorable move from the previous actual fill, up to four units. Adjust stops on earlier units as additions occur, following the original stop rules.
Original portfolio limits include 4 units per market, 6 in closely correlated markets, 10 in loosely correlated markets and 12 in one direction. Crypto correlation groups require an explicit adaptation, not a claim of exact replication.

## Separate experiment requirements
Use independent state, ledgers and reports; no live orders. Compare on the same frozen 50-symbol universe and same time interval. Use intraday data to resolve event order; flag ambiguous bars and model gaps, costs and funding. Report net PnL, return, win rate, profit factor, drawdown, trade counts, exposure and fees. Use a manual-only workflow until explicitly authorized to run alongside the current test. A 30-day sample is not sufficient to establish robustness.
