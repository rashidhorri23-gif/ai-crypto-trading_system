import unittest

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_daily_performance_report import (
    build_daily_performance_report,
    build_markdown_report,
)


class KopyonDailyPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.watch_report = {
            "generated_at": "2026-12-08T12:00:00+00:00",
            "selected_trader_count": 2,
            "summary": {
                "visible_traders": 1,
                "hidden_traders": 1,
                "api_errors": 0,
                "open_positions": 1,
                "entry_candidates": 0,
            },
            "traders": [
                {
                    "source": "okx-copy-trading",
                    "trader_id": "1",
                    "name": "Trader One",
                    "rank": 1,
                    "tier": "A",
                    "snapshot_status": "VISIBLE",
                    "open_position_count": 1,
                    "positions": [{
                        "entry_candidate": False,
                        "rejection_reasons": ["leverage_above_10x"],
                    }],
                    "alerts": [],
                },
                {
                    "source": "binance-copy-trading",
                    "trader_id": "2",
                    "name": "Trader Two",
                    "rank": 2,
                    "tier": "A",
                    "snapshot_status": "PORTFOLIO_HIDDEN",
                    "positions": [],
                    "alerts": [],
                },
            ],
        }
        self.ledger = {
            "trades": [
                {
                    "source": "okx-copy-trading", "trader_id": "1", "trader_name": "Trader One",
                    "symbol": "BTCUSDT", "side": "LONG", "leverage": 3,
                    "entry_price": 90000, "last_price": 91000, "margin_usdt": 100,
                    "last_roi_percent": 3, "status": "OPEN",
                    "opened_at": "2026-12-08T08:00:00+00:00",
                },
                {
                    "source": "okx-copy-trading", "trader_id": "1", "trader_name": "Trader One",
                    "symbol": "ETHUSDT", "side": "SHORT", "leverage": 2,
                    "entry_price": 3000, "exit_price": 2850, "margin_usdt": 100,
                    "realized_pnl_usdt_gross": 10, "status": "CLOSED_TAKE_PROFIT",
                    "opened_at": "2026-12-07T08:00:00+00:00",
                    "closed_at": "2026-12-08T09:00:00+00:00",
                },
            ]
        }

    def test_daily_totals_and_trader_metrics(self):
        report = build_daily_performance_report(self.watch_report, self.ledger)
        summary = report["summary"]
        self.assertEqual(summary["signal_status"], "NO_ENTRY_CANDIDATES_VISIBILITY_LIMITED")
        self.assertEqual(summary["paper_trades_opened_today"], 1)
        self.assertEqual(summary["paper_trades_closed_today"], 1)
        self.assertEqual(summary["paper_realized_pnl_usdt_gross_today"], 10)
        self.assertAlmostEqual(summary["paper_open_unrealized_pnl_usdt_gross"], 3)
        trader = report["traders"][0]
        self.assertEqual(trader["entry_blockers"], {"leverage_above_10x": 1})
        self.assertEqual(trader["paper_trades_closed"], 1)
        self.assertEqual(trader["paper_win_rate_percent"], 100)

    def test_no_candidate_with_api_error_is_marked_incomplete(self):
        watch = dict(self.watch_report)
        watch["summary"] = dict(self.watch_report["summary"], api_errors=1, hidden_traders=0)
        report = build_daily_performance_report(watch, {"trades": []})
        self.assertEqual(report["summary"]["signal_status"], "NO_ENTRY_CANDIDATES_API_ERRORS")

    def test_markdown_explains_report_does_not_change_ta_signals(self):
        report = build_daily_performance_report(self.watch_report, self.ledger)
        markdown = build_markdown_report(report)
        self.assertIn("does not generate, suppress, or modify technical-analysis LONG/SHORT signals", markdown)
        self.assertIn("hidden portfolios", markdown)


if __name__ == "__main__":
    unittest.main()
