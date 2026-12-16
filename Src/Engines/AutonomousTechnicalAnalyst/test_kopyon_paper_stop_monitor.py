import unittest
from datetime import datetime, timezone

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_paper_stop_monitor import (
    _candle_exit,
    run_monitor,
    update_paper_trades,
)


class PaperStopMonitorTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

    def trade(self, side="LONG"):
        return {
            "trade_key": "test:position:1",
            "symbol": "BTCUSDT",
            "okx_instrument": "BTC-USDT-SWAP",
            "side": side,
            "entry_price": 100.0,
            "leverage": 5.0,
            "margin_usdt": 100.0,
            "status": "OPEN",
            "opened_at": "2026-12-16T11:00:00+00:00",
        }

    def candle(self, ts=1797422340000, open_price=100, high=101, low=99, close=100):
        return {
            "timestamp_ms": ts,
            "open": float(open_price),
            "high": float(high),
            "low": float(low),
            "close": float(close),
        }

    def test_long_stop_is_detected_from_one_minute_low(self):
        trade = self.trade("LONG")
        outcome = _candle_exit(trade, self.candle(high=101, low=95, close=99))
        self.assertEqual(outcome[0], "CLOSED_STOP_LOSS")
        self.assertAlmostEqual(outcome[1], 96.0)

    def test_short_stop_is_detected_from_one_minute_high(self):
        trade = self.trade("SHORT")
        outcome = _candle_exit(trade, self.candle(high=105, low=99, close=101))
        self.assertEqual(outcome[0], "CLOSED_STOP_LOSS")
        self.assertAlmostEqual(outcome[1], 104.0)

    def test_gap_through_long_stop_uses_candle_open(self):
        outcome = _candle_exit(self.trade("LONG"), self.candle(open_price=94, high=96, low=93, close=95))
        self.assertEqual(outcome[0], "CLOSED_STOP_LOSS")
        self.assertEqual(outcome[1], 94.0)
        self.assertEqual(outcome[2], 96.0)

    def test_gap_through_short_stop_uses_candle_open(self):
        outcome = _candle_exit(self.trade("SHORT"), self.candle(open_price=106, high=107, low=105, close=106))
        self.assertEqual(outcome[0], "CLOSED_STOP_LOSS")
        self.assertEqual(outcome[1], 106.0)
        self.assertEqual(outcome[2], 104.0)

    def test_stop_wins_when_stop_and_target_are_both_touched(self):
        outcome = _candle_exit(self.trade("LONG"), self.candle(open_price=100, high=107, low=95, close=101))
        self.assertEqual(outcome[0], "CLOSED_STOP_LOSS")

    def test_long_and_short_take_profit(self):
        long_outcome = _candle_exit(self.trade("LONG"), self.candle(high=107, low=99))
        short_outcome = _candle_exit(self.trade("SHORT"), self.candle(high=101, low=93))
        self.assertEqual(long_outcome[0], "CLOSED_TAKE_PROFIT")
        self.assertEqual(short_outcome[0], "CLOSED_TAKE_PROFIT")

    def test_monitor_closes_trade_and_records_gap_and_candle(self):
        ledger = {"trades": [self.trade("LONG")]}
        candles = {"BTC-USDT-SWAP": [
            self.candle(ts=1797422340000, open_price=94, high=96, low=93, close=95)
        ]}
        summary = update_paper_trades(ledger, candles, self.now)
        trade = ledger["trades"][0]
        self.assertEqual(summary["closed_this_run"], 1)
        self.assertEqual(trade["status"], "CLOSED_STOP_LOSS")
        self.assertEqual(trade["exit_detection"], "CONFIRMED_1M_OHLC")
        self.assertEqual(trade["exit_price"], 94.0)
        self.assertEqual(trade["exit_trigger_price"], 96.0)
        self.assertGreater(trade["exit_price_gap_percent"], 0)

    def test_legacy_trade_only_checks_latest_candle_on_first_run(self):
        ledger = {"trades": [self.trade("LONG")]}
        candles = {"BTC-USDT-SWAP": [
            self.candle(ts=1797422100000, low=90),
            self.candle(ts=1797422160000, low=90),
            self.candle(ts=1797422220000, low=99),
        ]}
        update_paper_trades(ledger, candles, self.now)
        self.assertEqual(ledger["trades"][0]["status"], "OPEN")
        self.assertEqual(ledger["trades"][0]["last_stop_monitor_candle_ts"], 1797422220000)

    def test_monitor_uses_one_public_fetch_per_unique_instrument_and_no_kopyon(self):
        ledger = {"trades": [self.trade("LONG"), {**self.trade("SHORT"), "trade_key": "second"}]}
        calls = []
        def fetcher(instrument):
            calls.append(instrument)
            return [self.candle(ts=1797422340000)]
        report = run_monitor(ledger, candle_fetcher=fetcher, observed_at=self.now)
        self.assertEqual(calls, ["BTC-USDT-SWAP"])
        self.assertEqual(report["kopyon_api_requests"], 0)
        self.assertFalse(report["real_exchange_orders_placed"])


if __name__ == "__main__":
    unittest.main()
