import unittest

from Src.Engines.AutonomousTechnicalAnalyst.trader_signal_alignment import (
    build_alignment_report,
)


class TraderSignalAlignmentTests(unittest.TestCase):
    def setUp(self):
        self.trader_state = {
            "selection": [{"trader_id": "T1", "name": "Trader One"}],
            "traders": {"T1": {"hidden": False, "positions": {}}},
        }

    def _analytics(self, trades):
        return {
            "traders": {
                "T1": {
                    "name": "Trader One",
                    "history_trades": {
                        str(index): {
                            "positionId": str(index),
                            "symbol": "BTCUSDT",
                            "side": trade["side"],
                            "status": "CLOSED",
                            "leverage": trade.get("leverage", 5),
                            "roi": trade.get("roi", 0.01),
                            "entryPrice": trade.get("entry", 100),
                            "closePrice": trade.get("close", 108),
                            "openedAt": trade["opened"],
                            "closedAt": trade["closed"],
                            "grossPnl": trade.get("pnl", 8),
                            "pnlCurrency": "USDT",
                        }
                        for index, trade in enumerate(trades, start=1)
                    },
                    "history_last_fetched_at": "2026-01-01T02:00:00+00:00",
                    "history_provider_total": len(trades),
                    "trade_history_sample": {"coverage": "PARTIAL_INCREMENTAL_SAMPLE"},
                }
            }
        }

    def _signal(self, analysis_id, generated_at, decision, entry=None, sl=None, tp1=None):
        return {
            "analysis_id": analysis_id,
            "generated_at": generated_at,
            "decision": decision,
            "confidence": 70,
            "entry": entry or {"entry_type": "NONE"},
            "stop_loss": sl,
            "take_profit_1": tp1,
        }

    def test_latest_preceding_analysis_gets_each_trade_once(self):
        signals = [
            self._signal("WAIT-1", "2026-01-01T00:00:00+00:00", "WAIT"),
            self._signal(
                "LONG-1",
                "2026-01-01T00:30:00+00:00",
                "LONG",
                {
                    "entry_type": "LIMIT",
                    "entry_price": 100,
                    "entry_expires_at": "2026-01-01T01:30:00+00:00",
                },
                sl=95,
                tp1=110,
            ),
        ]
        trades = [
            {"side": "LONG", "opened": 1767226800000, "closed": 1767227400000},
            {"side": "LONG", "opened": 1767228300000, "closed": 1767229200000, "entry": 101, "close": 109},
            {"side": "SHORT", "opened": 1767228360000, "closed": 1767229260000, "entry": 99, "close": 96},
        ]
        report = build_alignment_report(
            {"analyses": signals},
            self._analytics(trades),
            self.trader_state,
            generated_at="2026-01-01T02:00:00+00:00",
        )

        details = report["ai_signal_comparison"]["signal_details"]
        self.assertEqual(details[0]["trader_entries_while_ai_waited"], 1)
        self.assertEqual(details[1]["copyable_trader_entries_in_signal_window"], 2)
        self.assertEqual(details[1]["same_direction_entries"], 1)
        self.assertEqual(details[1]["opposite_direction_entries"], 1)
        self.assertEqual(report["ai_signal_comparison"]["direction_agreement_rate_pct"], 50.0)

    def test_high_leverage_trade_is_not_used_for_copyable_alignment(self):
        signals = [
            self._signal(
                "SHORT-1",
                "2026-01-01T00:00:00+00:00",
                "SHORT",
                {
                    "entry_type": "LIMIT",
                    "entry_price": 100,
                    "entry_expires_at": "2026-01-01T01:00:00+00:00",
                },
                sl=105,
                tp1=90,
            )
        ]
        trades = [
            {"side": "SHORT", "opened": 1767225900000, "closed": 1767226200000, "leverage": 25}
        ]
        report = build_alignment_report(
            {"analyses": signals},
            self._analytics(trades),
            self.trader_state,
            generated_at="2026-01-01T02:00:00+00:00",
        )
        self.assertEqual(report["trader_btc_activity"]["btc_trades_observed"], 1)
        self.assertEqual(report["trader_btc_activity"]["above_10x_trades_excluded_from_copyable_benchmark"], 1)
        self.assertEqual(report["ai_signal_comparison"]["matched_directional_trader_entries"], 0)
        self.assertIsNone(report["ai_signal_comparison"]["direction_agreement_rate_pct"])

    def test_entry_gap_and_exit_distance_are_reported_without_claiming_tpsl(self):
        signal = self._signal(
            "LONG-1",
            "2026-01-01T00:00:00+00:00",
            "LONG",
            {
                "entry_type": "LIMIT",
                "entry_price": 100,
                "entry_expires_at": "2026-01-01T01:00:00+00:00",
            },
            sl=95,
            tp1=110,
        )
        trade = {
            "side": "LONG",
            "opened": 1767225900000,
            "closed": 1767226200000,
            "entry": 101,
            "close": 109,
        }
        report = build_alignment_report(
            {"analyses": [signal]},
            self._analytics([trade]),
            self.trader_state,
            generated_at="2026-01-01T02:00:00+00:00",
        )
        match = report["ai_signal_comparison"]["signal_details"][0]["matched_trades"][0]
        self.assertAlmostEqual(match["entry_price_difference_pct_vs_ai"], 1.0)
        self.assertAlmostEqual(match["entry_adverse_gap_pct_vs_ai"], 1.0)
        self.assertEqual(match["exit_price_at_or_beyond_ai_tp1"], False)
        self.assertEqual(match["exit_price_at_or_beyond_ai_sl"], False)
        self.assertAlmostEqual(match["trade_duration_minutes"], 5.0)
        self.assertAlmostEqual(match["exit_distance_to_ai_tp1_pct"], 100 / 109)
        self.assertAlmostEqual(match["exit_distance_to_ai_sl_pct"], 1400 / 109)
        self.assertFalse(match["explicit_trader_tpsl_available"])
        self.assertEqual(report["trader_btc_activity"]["explicit_trader_tpsl_records"], 0)

    def test_hidden_portfolio_open_positions_are_not_assumed_flat_or_read(self):
        state = {
            "selection": [{"trader_id": "T1", "name": "Trader One"}],
            "traders": {
                "T1": {
                    "hidden": True,
                    "positions": {
                        "p1": {
                            "symbol": "BTCUSDT",
                            "side": "LONG",
                            "openedAt": 1767225600000,
                            "leverage": 5,
                        }
                    },
                }
            },
        }
        report = build_alignment_report(
            {"analyses": []},
            {"traders": {"T1": {"history_trades": {}}}},
            state,
            generated_at="2026-01-01T02:00:00+00:00",
        )
        self.assertEqual(report["trader_btc_activity"]["open_btc_positions_observed"], 0)
        self.assertTrue(report["source_coverage"]["trader_coverage"][0]["portfolio_hidden"])

    def test_wait_activity_is_not_counted_as_directional_disagreement(self):
        signal = self._signal("WAIT-1", "2026-01-01T00:00:00+00:00", "WAIT")
        trade = {
            "side": "SHORT",
            "opened": 1767225900000,
            "closed": 1767226200000,
        }
        report = build_alignment_report(
            {"analyses": [signal]},
            self._analytics([trade]),
            self.trader_state,
            generated_at="2026-01-01T02:00:00+00:00",
        )
        comparison = report["ai_signal_comparison"]
        self.assertEqual(comparison["trader_entries_during_ai_wait_windows"], 1)
        self.assertEqual(comparison["matched_directional_trader_entries"], 0)
        self.assertIsNone(comparison["direction_agreement_rate_pct"])


if __name__ == "__main__":
    unittest.main()
