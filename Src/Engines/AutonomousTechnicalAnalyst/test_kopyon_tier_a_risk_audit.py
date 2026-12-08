import unittest

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_tier_a_risk_audit import (
    build_markdown_report,
    build_risk_audit,
)


class KopyonTierARiskAuditTests(unittest.TestCase):
    def test_builds_descriptive_flags_without_changing_trading_safety(self):
        report = {
            "generated_at": "2026-12-08T00:00:00+00:00",
            "sample_size": 50,
            "source_count": 1,
            "api_request_count": 100,
            "api_request_limit": 2500,
            "safety": {
                "read_only": True,
                "paper_trading_state_modified": False,
                "real_exchange_orders_placed": False,
            },
            "sources": [{
                "source": "test-exchange",
                "label": "Test Exchange",
                "traders": [
                    {
                        "trader_id": "A1",
                        "name": "Gross high leverage",
                        "deep_validation": {
                            "complete": True,
                            "metrics": {
                                "valid_closed_trades": 28,
                                "win_rate": 1.0,
                                "profit_factor": None,
                                "pnl": 100.0,
                                "pnl_basis": "gross",
                                "average_win": 10.0,
                                "average_loss": None,
                                "expectancy_per_trade": 3.57,
                                "realized_peak_to_trough_drawdown": 0.0,
                                "max_consecutive_losses": 0,
                                "average_leverage": 12.0,
                                "above_10x_ratio": 0.25,
                            },
                            "reassessed_assessment": {
                                "tier": "A",
                                "pnl_currency": "USDT",
                                "max_drawdown": 0.0,
                                "portfolio_visible": False,
                                "entry_ready": False,
                                "open_position_alerts": [],
                            },
                        },
                    },
                    {
                        "trader_id": "B1",
                        "name": "Net lower leverage",
                        "deep_validation": {
                            "complete": True,
                            "metrics": {
                                "valid_closed_trades": 100,
                                "win_rate": 0.7,
                                "profit_factor": 2.0,
                                "pnl": 50.0,
                                "pnl_basis": "net",
                                "average_win": 2.0,
                                "average_loss": -1.0,
                                "expectancy_per_trade": 0.5,
                                "realized_peak_to_trough_drawdown": 5.0,
                                "max_consecutive_losses": 4,
                                "average_leverage": 3.0,
                                "above_10x_ratio": 0.0,
                            },
                            "reassessed_assessment": {
                                "tier": "A",
                                "pnl_currency": "USDT",
                                "max_drawdown": 0.1,
                                "portfolio_visible": True,
                                "entry_ready": False,
                                "open_position_alerts": [],
                            },
                        },
                    },
                    {
                        "trader_id": "C1",
                        "name": "Deep Tier C",
                        "deep_validation": {
                            "complete": True,
                            "metrics": {"valid_closed_trades": 100},
                            "reassessed_assessment": {"tier": "C"},
                        },
                    },
                ],
            }],
        }

        audit = build_risk_audit(report)
        by_id = {item["trader_id"]: item for item in audit["candidates"]}

        self.assertEqual(audit["candidate_count"], 2)
        self.assertEqual(audit["summary"]["sample_below_50"], 1)
        self.assertEqual(audit["summary"]["gross_or_mixed_pnl_basis"], 1)
        self.assertEqual(audit["summary"]["undefined_profit_factor"], 1)
        self.assertEqual(by_id["A1"]["risk_flag_count"], 4)
        self.assertIn("average_leverage_over_10x", by_id["A1"]["risk_flags"])
        self.assertIn("over_10pct_trades_above_10x", by_id["A1"]["risk_flags"])
        self.assertEqual(by_id["B1"]["risk_flag_count"], 0)
        self.assertEqual(by_id["B1"]["review_order"], 1)
        self.assertTrue(audit["methodology"]["no_composite_risk_score"])
        self.assertFalse(audit["safety"]["paper_trading_state_modified"])
        self.assertIn("not a copy recommendation", build_markdown_report(audit))


if __name__ == "__main__":
    unittest.main()
