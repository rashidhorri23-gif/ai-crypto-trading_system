import tempfile
import unittest
from unittest.mock import Mock, patch
import requests
from datetime import datetime, timezone
from pathlib import Path

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_multi_source_audit import (
    SOURCE_CONFIGS,
    KopyonAuditClient,
    KopyonAuditBudgetExceeded,
    _find_exit_fields,
    _position_summary,
    assess_copy_quality,
    audit_source,
    summarize_source,
    build_markdown_report,
    build_quality_watchlist,
)


class FakeClient:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []
        self.request_count = 0

    def get(self, source, endpoint, params=None):
        self.calls.append((source, endpoint, params))
        self.request_count += 1
        key = (source, endpoint)
        response = self.responses.get(key, {})
        if isinstance(response, Exception):
            raise response
        return response


class KopyonMultiSourceAuditTests(unittest.TestCase):
    def test_cross_exchange_quality_accepts_low_leverage_position_without_age_limit(self):
        observed_at = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        observed_ms = int(observed_at.timestamp() * 1000)
        history_rows = []
        for index in range(20):
            history_rows.append({
                "positionId": str(index),
                "symbol": "BTCUSDT",
                "side": "LONG",
                "leverage": 5,
                "closePrice": 101,
                "closedVolume": 1,
                "closedAt": observed_ms - (index + 1) * 60000,
                "pnlCurrency": "USDT",
                "netPnl": 10 if index < 15 else -5,
            })
        trader = {
            "leaderboard": {
                "winRate": 0.75,
                "maxDrawdown": 0.10,
                "sharpeRatio": 2.0,
                "copierPnl": 20,
                "copiers": 4,
            },
            "profile": {"ok": True, "data": {"sourceDetails": {"positionsHidden": False}}},
            "open_positions_response": {
                "ok": True,
                "data": {
                    "hidden": False,
                    "positions": [{
                        "symbol": "BTCUSDT",
                        "side": "LONG",
                        "size": 0.01,
                        "leverage": 3,
                        "pnlCurrency": "USDT",
                        "openedAt": observed_ms - 3 * 60 * 60 * 1000,
                        "roi": 0.10,
                    }],
                },
            },
            "position_history": {"hidden": False, "rows": history_rows},
        }

        assessment = assess_copy_quality(trader, observed_at=observed_at)

        self.assertTrue(assessment["qualified"])
        self.assertEqual(assessment["sample_size"], 20)
        self.assertAlmostEqual(assessment["win_rate"], 0.75)
        self.assertAlmostEqual(assessment["pnl"], 125.0)
        self.assertAlmostEqual(assessment["profit_factor"], 6.0)
        self.assertTrue(assessment["entry_ready"])
        self.assertEqual(assessment["entry_ready_positions"][0]["symbol"], "BTCUSDT")

    def test_negative_roi_open_position_is_alerted_but_not_entry_ready(self):
        observed_at = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        observed_ms = int(observed_at.timestamp() * 1000)
        history_rows = [{
            "status": "CLOSED", "leverage": 3,
            "closedAt": observed_ms - index * 1000,
            "pnlCurrency": "USDT", "netPnl": 10 if index < 15 else -5,
        } for index in range(20)]
        trader = {
            "leaderboard": {"winRate": 0.75, "maxDrawdown": 0.10, "sharpeRatio": 2.0, "copierPnl": 20},
            "profile": {"ok": True, "data": {"sourceDetails": {"positionsHidden": False}}},
            "open_positions_response": {"ok": True, "data": {"hidden": False, "positions": [{
                "symbol": "BTCUSDT", "side": "LONG", "size": 0.01,
                "leverage": 3, "pnlCurrency": "USDT", "roi": -0.08,
                "unrealizedPnl": -4,
                "openedAt": observed_ms - 4 * 60 * 60 * 1000,
            }]}},
            "position_history": {"hidden": False, "rows": history_rows},
        }

        assessment = assess_copy_quality(trader, observed_at=observed_at)

        self.assertEqual(assessment["tier"], "A")
        self.assertFalse(assessment["entry_ready"])
        self.assertEqual(len(assessment["open_position_alerts"]), 1)
        self.assertEqual(assessment["open_position_alerts"][0]["status"], "OPEN_POSITION_IN_LOSS")
        self.assertAlmostEqual(assessment["open_position_alerts"][0]["roi_percent"], -8.0)
        self.assertIn("negative_roi_open_position_alert_only", assessment["entry_rejection_reasons"])

    def test_roi_at_twenty_percent_or_above_is_not_entry_ready(self):
        observed_at = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        observed_ms = int(observed_at.timestamp() * 1000)
        history_rows = [{
            "status": "CLOSED", "leverage": 3,
            "closedAt": observed_ms - index * 1000,
            "pnlCurrency": "USDT", "netPnl": 10 if index < 15 else -5,
        } for index in range(20)]
        trader = {
            "leaderboard": {"winRate": 0.75, "maxDrawdown": 0.10, "sharpeRatio": 2.0, "copierPnl": 20},
            "profile": {"ok": True, "data": {"sourceDetails": {"positionsHidden": False}}},
            "open_positions_response": {"ok": True, "data": {"hidden": False, "positions": [{
                "symbol": "BTCUSDT", "side": "LONG", "size": 0.01,
                "leverage": 3, "pnlCurrency": "USDT", "roi": 0.20,
            }]}},
            "position_history": {"hidden": False, "rows": history_rows},
        }

        assessment = assess_copy_quality(trader, observed_at=observed_at)

        self.assertFalse(assessment["entry_ready"])
        self.assertIn("roi_at_or_above_20_percent", assessment["entry_rejection_reasons"])

    def test_leverage_ten_is_allowed_when_other_entry_gates_pass(self):
        observed_at = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        observed_ms = int(observed_at.timestamp() * 1000)
        history_rows = [{
            "status": "CLOSED", "leverage": 3,
            "closedAt": observed_ms - index * 1000,
            "pnlCurrency": "USDT", "netPnl": 10 if index < 15 else -5,
        } for index in range(20)]
        trader = {
            "leaderboard": {"winRate": 0.75, "maxDrawdown": 0.10, "sharpeRatio": 2.0, "copierPnl": 20},
            "profile": {"ok": True, "data": {"sourceDetails": {"positionsHidden": False}}},
            "open_positions_response": {"ok": True, "data": {"hidden": False, "positions": [{
                "symbol": "BTCUSDT", "side": "LONG", "size": 0.01,
                "leverage": 10, "pnlCurrency": "USDT", "roi": 0.10,
            }]}},
            "position_history": {"hidden": False, "rows": history_rows},
        }

        assessment = assess_copy_quality(trader, observed_at=observed_at)

        self.assertEqual(assessment["tier"], "A")
        self.assertTrue(assessment["entry_ready"])
        self.assertEqual(assessment["entry_ready_positions"][0]["leverage"], 10)

    def test_leverage_above_ten_is_not_entry_ready(self):
        observed_at = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        observed_ms = int(observed_at.timestamp() * 1000)
        history_rows = [{
            "status": "CLOSED", "leverage": 3,
            "closedAt": observed_ms - index * 1000,
            "pnlCurrency": "USDT", "netPnl": 10 if index < 15 else -5,
        } for index in range(20)]
        trader = {
            "leaderboard": {"winRate": 0.75, "maxDrawdown": 0.10, "sharpeRatio": 2.0, "copierPnl": 20},
            "profile": {"ok": True, "data": {"sourceDetails": {"positionsHidden": False}}},
            "open_positions_response": {"ok": True, "data": {"hidden": False, "positions": [{
                "symbol": "BTCUSDT", "side": "LONG", "size": 0.01,
                "leverage": 11, "pnlCurrency": "USDT", "roi": 0.10,
            }]}},
            "position_history": {"hidden": False, "rows": history_rows},
        }

        assessment = assess_copy_quality(trader, observed_at=observed_at)

        self.assertFalse(assessment["entry_ready"])
        self.assertIn("leverage_above_10x", assessment["entry_rejection_reasons"])

    def test_cross_exchange_quality_rejects_high_leverage_history(self):
        history_rows = []
        for index in range(20):
            history_rows.append({
                "positionId": str(index),
                "symbol": "BTCUSDT",
                "side": "SHORT",
                "leverage": 20 if index < 8 else 5,
                "closePrice": 99,
                "closedVolume": 1,
                "closedAt": 1796600000000 - index * 1000,
                "pnlCurrency": "USDT",
                "netPnl": 5,
            })
        trader = {
            "leaderboard": {"winRate": 0.9, "maxDrawdown": 0.05, "copierPnl": 10, "copiers": 2},
            "open_positions_response": {"ok": True, "data": {"hidden": False, "positions": []}},
            "position_history": {"hidden": False, "rows": history_rows},
        }

        assessment = assess_copy_quality(
            trader,
            observed_at=datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc),
        )

        self.assertTrue(assessment["qualified"])
        self.assertEqual(assessment["tier"], "B")
        self.assertEqual(assessment["high_leverage_count"], 8)
        self.assertIn("historical_high_leverage_ratio_above_30_percent", assessment["tier_a_reasons"])
        self.assertFalse(assessment["entry_ready"])

    def test_ten_trade_candidate_is_tier_b_watchlist_only(self):
        history_rows = []
        for index in range(10):
            history_rows.append({
                "positionId": str(index),
                "symbol": "BTCUSDT",
                "side": "LONG",
                "leverage": 3,
                "closePrice": 101,
                "closedVolume": 1,
                "closedAt": 1796600000000 - index * 1000,
                "pnlCurrency": "USDT",
                "netPnl": 10 if index < 6 else -5,
            })
        trader = {
            "leaderboard": {"winRate": 0.60, "maxDrawdown": 0.20},
            "profile": {"ok": True, "data": {"sourceDetails": {"positionsHidden": False}}},
            "open_positions_response": {"ok": True, "data": {"hidden": False, "positions": []}},
            "position_history": {"hidden": False, "rows": history_rows},
        }

        assessment = assess_copy_quality(
            trader,
            observed_at=datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc),
        )

        self.assertEqual(assessment["tier"], "B")
        self.assertTrue(assessment["qualified"])
        self.assertEqual(assessment["sample_size"], 10)
        self.assertFalse(assessment["entry_ready"])
        self.assertIn("tier_b_or_c_not_eligible_for_new_paper_trade", assessment["entry_rejection_reasons"])

    def test_tokenized_equity_position_is_rejected_as_non_crypto(self):
        observed_at = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        observed_ms = int(observed_at.timestamp() * 1000)
        history_rows = [{
            "status": "CLOSED",
            "leverage": 3,
            "closedAt": observed_ms - index * 1000,
            "pnlCurrency": "USDT",
            "netPnl": 10 if index < 15 else -5,
        } for index in range(20)]
        trader = {
            "leaderboard": {"winRate": 0.75, "maxDrawdown": 0.10},
            "profile": {"ok": True, "data": {"sourceDetails": {"positionsHidden": False}}},
            "open_positions_response": {
                "ok": True,
                "data": {
                    "hidden": False,
                    "positions": [{
                        "symbol": "NVDAUSDT",
                        "side": "LONG",
                        "size": 1,
                        "leverage": 3,
                        "pnlCurrency": "USDT",
                        "openedAt": observed_ms - 5 * 60000,
                        "roi": 0.05,
                    }],
                },
            },
            "position_history": {"hidden": False, "rows": history_rows},
        }

        assessment = assess_copy_quality(trader, observed_at=observed_at)

        self.assertEqual(assessment["tier"], "A")
        self.assertFalse(assessment["entry_ready"])
        self.assertIn("non_crypto_or_unsupported_symbol", assessment["entry_rejection_reasons"])

    def test_hyperliquid_history_is_assessed_in_native_usdc(self):
        observed_at = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        history_rows = [{
            "status": "CLOSED",
            "symbol": "BTCUSD",
            "leverage": 3,
            "closedAt": int(observed_at.timestamp() * 1000) - index * 1000,
            "closePrice": 100,
            "closedVolume": 1,
            "pnlCurrency": "USDC",
            "netPnl": 5 if index < 15 else -2,
        } for index in range(20)]
        trader = {
            "source": "hyperliquid",
            "leaderboard": {"winRate": 0.75, "maxDrawdown": 0.10},
            "position_history": {"hidden": False, "rows": history_rows},
            "open_positions_response": {"ok": True, "data": {"hidden": False, "positions": []}},
        }

        assessment = assess_copy_quality(trader, observed_at=observed_at)

        self.assertEqual(assessment["pnl_currency"], "USDC")
        self.assertEqual(assessment["sample_size"], 20)
        self.assertEqual(assessment["tier"], "A")
        self.assertFalse(assessment["entry_ready"])

    def test_hyperliquid_history_without_leverage_is_watchlist_only(self):
        observed_at = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        history_rows = [{
            "status": "CLOSED",
            "symbol": "BTCUSD",
            "closedAt": int(observed_at.timestamp() * 1000) - index * 1000,
            "closePrice": 100,
            "closedVolume": 1,
            "pnlCurrency": "USDC",
            "netPnl": 5 if index < 15 else -2,
        } for index in range(20)]
        trader = {
            "source": "hyperliquid",
            "leaderboard": {"winRate": 0.75, "maxDrawdown": 0.10},
            "position_history": {"hidden": False, "rows": history_rows},
            "open_positions_response": {"ok": True, "data": {"hidden": False, "positions": []}},
        }

        assessment = assess_copy_quality(trader, observed_at=observed_at)

        self.assertEqual(assessment["pnl_currency"], "USDC")
        self.assertEqual(assessment["sample_size"], 20)
        self.assertTrue(assessment["qualified"])
        self.assertEqual(assessment["tier"], "B")
        self.assertFalse(assessment["leverage_data_complete"])
        self.assertIsNone(assessment["high_leverage_ratio"])
        self.assertIn("historical_leverage_data_incomplete", assessment["tier_a_reasons"])
        self.assertFalse(assessment["entry_ready"])

    def test_exit_field_detection_finds_nested_tp_sl_and_trigger_fields(self):
        payload = {
            "sourceDetails": {
                "tpTriggerPx": "105.5",
                "slOrdPx": "95.0",
                "unrelated": {"leverage": 5},
            },
            "orders": [
                {"isPositionTpsl": True, "triggerPx": "95.0", "orderType": "Stop"},
            ],
        }
        found = _find_exit_fields(payload)
        self.assertEqual(found["sourceDetails.tpTriggerPx"], "105.5")
        self.assertEqual(found["sourceDetails.slOrdPx"], "95.0")
        self.assertTrue(found["orders[0].isPositionTpsl"])
        self.assertEqual(found["orders[0].triggerPx"], "95.0")
        self.assertEqual(found["orders[0].orderType"], "Stop")

    def test_position_summary_converts_roi_fraction_to_percent(self):
        position = {
            "symbol": "BTCUSDT", "side": "LONG", "entryPrice": 100,
            "markPrice": 102, "leverage": 5, "roi": 0.12,
            "sourceDetails": {"tpTriggerPx": 110},
        }
        summary = _position_summary(position)
        self.assertAlmostEqual(summary["roi_percent"], 12.0)
        self.assertEqual(summary["exit_fields"]["sourceDetails.tpTriggerPx"], 110)

    def test_audit_source_reads_supported_endpoints_and_preserves_hidden_state(self):
        source = "okx-copy-trading"
        responses = {
            (source, "traders"): {"traders": [{"traderId": "T1", "name": "Trader One"}], "hasMore": True},
            (source, "traderProfile"): {
                "traderId": "T1",
                "name": "Trader One",
                "sourceDetails": {"kind": "portfolio", "daysActive": 120, "positionsHidden": True},
            },
            (source, "performance"): {"period": "30D", "copierPnl": 50},
            (source, "openPositions"): {
                "hidden": True, "hiddenPositions": 2,
                "positions": [{"symbol": "BTCUSDT", "side": "LONG", "entryPrice": 100,
                               "markPrice": 102, "leverage": 5, "roi": 0.12}],
            },
            (source, "positionHistory"): {"hidden": False, "positions": [{"status": "CLOSED"}]},
            (source, "orderHistory"): {"hidden": False, "orders": [{"orderType": "limit"}]},
        }
        client = FakeClient(responses)
        result = audit_source(client, source, SOURCE_CONFIGS[source], sample_size=1)

        self.assertEqual(result["status"], "OK")
        self.assertTrue(result["traders"][0]["positions_hidden"])
        self.assertEqual(result["traders"][0]["hidden_position_count"], 2)
        self.assertEqual(result["traders"][0]["profile_visibility"], {
            "kind": "portfolio", "days_active": 120, "positions_hidden": True,
        })
        self.assertEqual(result["summary"]["visible_open_positions"], 1)
        self.assertEqual(result["summary"]["closed_history_rows"], 1)
        self.assertEqual(
            result["traders"][0]["tp_sl_audit"]["interpretation"],
            "No explicit TP/SL fields were exposed in the sampled open positions or order-history rows.",
        )
        self.assertEqual(client.request_count, 6)

    def test_source_without_order_history_is_reported_as_unknown_not_missing(self):
        source = "bybit-copy-trading"
        responses = {
            (source, "traders"): {"traders": [{"traderId": "T2"}]},
            (source, "traderProfile"): {},
            (source, "performance"): {},
            (source, "openPositions"): {"hidden": False, "positions": []},
            (source, "positionHistory"): {"hidden": False, "positions": []},
        }
        result = audit_source(FakeClient(responses), source, SOURCE_CONFIGS[source], sample_size=1)
        self.assertFalse(result["traders"][0]["order_history"]["available"])
        self.assertIn("remains unknown", result["traders"][0]["tp_sl_audit"]["interpretation"])

    def test_source_summary_and_markdown_report_include_audit_counts(self):
        report = {
            "generated_at": "2026-12-07T12:00:00+00:00",
            "sample_size": 1,
            "api_request_count": 6,
            "sources": [{
                "label": "Test Exchange",
                "status": "OK",
                "summary": {
                    "sampled_traders": 1,
                    "visible_open_positions": 2,
                    "traders_with_hidden_positions": 0,
                    "closed_history_rows": 3,
                    "open_positions_with_tp_sl_fields": 1,
                    "order_rows_with_exit_related_fields": 0,
                },
                "traders": [{
                    "name": "Trader One", "trader_id": "T1",
                    "tp_sl_audit": {"interpretation": "TP/SL fields found"},
                    "open_positions": [],
                }],
            }],
        }
        markdown = build_markdown_report(report)
        self.assertIn("Test Exchange", markdown)
        self.assertIn("TP/SL fields found", markdown)
        self.assertIn("no Paper Trading state changes", markdown)



    def test_api_client_enforces_per_run_request_budget(self):
        class FakeResponse:
            status_code = 200
            headers = {}

            def raise_for_status(self):
                return None

            def json(self):
                return {"data": {"ok": True}}

        class FakeSession:
            def __init__(self):
                self.calls = 0

            def get(self, *args, **kwargs):
                self.calls += 1
                return FakeResponse()

        session = FakeSession()
        client = KopyonAuditClient("test-key", session=session, max_requests=1)

        self.assertEqual(client.get("binance-copy-trading", "traders"), {"ok": True})
        with self.assertRaises(KopyonAuditBudgetExceeded):
            client.get("binance-copy-trading", "performance")

        self.assertEqual(session.calls, 1)
        self.assertEqual(client.request_count, 1)
        self.assertTrue(client.budget_exhausted)

    def test_api_client_rejects_nonpositive_request_budget(self):
        with self.assertRaises(ValueError):
            KopyonAuditClient("test-key", max_requests=0)



    def test_quality_watchlist_exports_a_and_b_but_never_allows_b_entry(self):
        report = {
            "generated_at": "2026-12-07T13:00:00+00:00",
            "source_count": 2,
            "sample_size": 20,
            "api_request_count": 120,
            "api_request_limit": 750,
            "sources": [
                {
                    "source": "binance-copy-trading",
                    "label": "Binance Copy Trading",
                    "traders": [
                        {
                            "trader_id": "A1",
                            "name": "Tier A Trader",
                            "profile_visibility": {
                                "kind": "CLASSIC", "days_active": 120, "positions_hidden": True,
                            },
                            "copy_quality_assessment": {
                                "tier": "A", "sample_size": 20, "win_rate": 0.7,
                                "pnl": 25, "pnl_currency": "USDT", "pnl_basis": "net",
                                "entry_ready": True,
                                "entry_ready_positions": [{"symbol": "BTCUSDT", "side": "LONG"}],
                            },
                        },
                        {
                            "trader_id": "B1",
                            "name": "Tier B Trader",
                            "copy_quality_assessment": {
                                "tier": "B", "sample_size": 12, "win_rate": 0.6,
                                "pnl": 3, "pnl_currency": "USDT", "pnl_basis": "net",
                                "entry_ready": True,
                                "entry_ready_positions": [{"symbol": "ETHUSDT", "side": "SHORT"}],
                            },
                        },
                        {
                            "trader_id": "C1",
                            "name": "Tier C Trader",
                            "copy_quality_assessment": {"tier": "C"},
                        },
                    ],
                },
                {
                    "source": "hyperliquid",
                    "label": "Hyperliquid",
                    "traders": [{
                        "trader_id": "H1",
                        "name": "USDC Trader",
                        "copy_quality_assessment": {
                            "tier": "B", "sample_size": 20, "win_rate": 0.55,
                            "pnl": 10, "pnl_currency": "USDC", "pnl_basis": "net",
                            "leverage_data_complete": False,
                        },
                    }],
                },
            ],
        }

        watchlist = build_quality_watchlist(report)
        by_id = {item["trader_id"]: item for item in watchlist["candidates"]}

        self.assertEqual(watchlist["summary"], {
            "tier_a": 1, "tier_b_watchlist_only": 2,
            "entry_ready": 1, "candidate_count": 3,
            "qualified_candidates_before_limit": 3, "selected_limit": 10,
        })
        self.assertTrue(by_id["A1"]["entry_ready"])
        self.assertEqual(by_id["A1"]["profile_visibility"], {
            "kind": "CLASSIC", "days_active": 120, "positions_hidden": True,
        })
        self.assertFalse(by_id["B1"]["entry_ready"])
        self.assertEqual(by_id["B1"]["entry_ready_positions"], [])
        self.assertEqual(by_id["B1"]["watchlist_status"], "WATCHLIST_ONLY")
        self.assertEqual(by_id["H1"]["pnl_currency"], "USDC")
        self.assertNotIn("C1", by_id)
        self.assertFalse(watchlist["safety"]["tier_b_can_open_paper_trade"])

    def test_quality_watchlist_selects_at_most_ten_and_ranks_tier_a_first(self):
        traders = []
        for index in range(15):
            tier = "A" if index < 5 else "B"
            traders.append({
                "trader_id": f"T{index:02d}",
                "name": f"Trader {index:02d}",
                "copy_quality_assessment": {
                    "tier": tier,
                    "sample_size": 20,
                    "win_rate": 0.60 + (index % 5) * 0.01,
                    "profit_factor": 1.2 + (index % 4) * 0.1,
                    "max_drawdown": 0.10,
                    "average_historical_leverage": 3.0 + index % 4,
                    "at_or_below_10x_ratio": 1.0,
                    "entry_ready": False,
                },
            })
        watchlist = build_quality_watchlist({
            "sources": [{"source": "test", "label": "Test", "traders": traders}],
        })
        self.assertEqual(len(watchlist["candidates"]), 10)
        self.assertEqual(watchlist["summary"]["tier_a"], 5)
        self.assertEqual(watchlist["summary"]["tier_b_watchlist_only"], 5)
        self.assertEqual([item["rank"] for item in watchlist["candidates"]], list(range(1, 11)))
        self.assertTrue(all(item["tier"] == "A" for item in watchlist["candidates"][:5]))
        self.assertTrue(all(item["tier"] == "B" for item in watchlist["candidates"][5:]))

    def test_quality_watchlist_rejects_limit_above_ten(self):
        with self.assertRaises(ValueError):
            build_quality_watchlist({"sources": []}, limit=11)

    def test_quality_watchlist_is_empty_when_no_a_or_b_candidates(self):
        watchlist = build_quality_watchlist({
            "sources": [{"source": "test", "traders": [
                {"trader_id": "C1", "copy_quality_assessment": {"tier": "C"}}
            ]}],
        })
        self.assertEqual(watchlist["candidates"], [])
        self.assertEqual(watchlist["summary"]["candidate_count"], 0)


    def test_audit_covers_exactly_the_eight_requested_copy_trading_sources(self):
        expected = {
            "binance-copy-trading",
            "bybit-copy-trading",
            "okx-copy-trading",
            "bitget-copy-trading",
            "gate-copy-trading",
            "bingx-copy-trading",
            "mexc-copy-trading",
            "kucoin-copy-trading",
        }
        self.assertEqual(set(SOURCE_CONFIGS), expected)
        self.assertNotIn("hyperliquid", SOURCE_CONFIGS)

    def test_mexc_and_kucoin_use_documented_30_day_pnl_leaderboards(self):
        for source in ("mexc-copy-trading", "kucoin-copy-trading"):
            with self.subTest(source=source):
                config = SOURCE_CONFIGS[source]
                self.assertEqual(config["leaderboard"]["period"], "30D")
                self.assertEqual(config["leaderboard"]["sortBy"], "pnl")
                self.assertEqual(config["leaderboard"]["rows"], 20)
                self.assertFalse(config["has_order_history"])

    def test_deep_history_metrics_calculate_win_loss_and_realized_drawdown(self):
        from Src.Engines.AutonomousTechnicalAnalyst.kopyon_multi_source_audit import _deep_history_metrics
        rows = [
            {"status": "CLOSED", "pnlCurrency": "USDT", "leverage": 3, "closedAt": 1000, "netPnl": 10},
            {"status": "CLOSED", "pnlCurrency": "USDT", "leverage": 5, "closedAt": 2000, "netPnl": -4},
            {"status": "CLOSED", "pnlCurrency": "USDT", "leverage": 8, "closedAt": 3000, "netPnl": -6},
            {"status": "CLOSED", "pnlCurrency": "USDT", "leverage": 3, "closedAt": 4000, "netPnl": 12},
        ]
        metrics = _deep_history_metrics(rows, "binance-copy-trading", limit=20)
        self.assertEqual(metrics["valid_closed_trades"], 4)
        self.assertAlmostEqual(metrics["win_rate"], 0.5)
        self.assertAlmostEqual(metrics["pnl"], 12)
        self.assertAlmostEqual(metrics["profit_factor"], 2.2)
        self.assertAlmostEqual(metrics["average_win"], 11)
        self.assertAlmostEqual(metrics["average_loss"], -5)
        self.assertAlmostEqual(metrics["realized_peak_to_trough_drawdown"], 10)
        self.assertEqual(metrics["max_consecutive_losses"], 2)

    def test_deep_validation_paginates_only_initial_tier_a_candidates(self):
        from Src.Engines.AutonomousTechnicalAnalyst.kopyon_multi_source_audit import deep_validate_tier_a_candidates
        first_rows = [{
            "positionId": str(i), "status": "CLOSED", "pnlCurrency": "USDT",
            "leverage": 3, "closedAt": 20000 - i, "netPnl": 2 if i < 15 else -1,
        } for i in range(20)]
        next_rows = [{
            "positionId": str(i), "status": "CLOSED", "pnlCurrency": "USDT",
            "leverage": 3, "closedAt": 10000 - i, "netPnl": 1,
        } for i in range(20, 40)]
        class PagingClient:
            def __init__(self):
                self.calls = []
            def get(self, source, endpoint, params=None):
                self.calls.append((source, endpoint, params))
                return {"positions": next_rows, "nextCursor": None}
        client = PagingClient()
        candidate = {
            "source": "binance-copy-trading", "trader_id": "tier-a-1",
            "position_history": {"hidden": False, "rows": first_rows},
            "position_history_response": {"data": {"nextCursor": "cursor-1"}},
            "copy_quality_assessment": {"tier": "A"},
            "leaderboard": {"winRate": 0.75, "maxDrawdown": 0.1, "sharpeRatio": 2, "copierPnl": 5, "copiers": 2},
            "open_positions_response": {"ok": True, "data": {"hidden": False, "positions": []}},
        }
        non_candidate = {
            "source": "binance-copy-trading", "trader_id": "tier-b-1",
            "position_history": {"hidden": False, "rows": first_rows},
            "copy_quality_assessment": {"tier": "B"},
        }
        sources = [{"source": "binance-copy-trading", "traders": [candidate, non_candidate]}]
        deep_validate_tier_a_candidates(client, sources, max_trades=40)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][2]["rows"], 20)
        self.assertEqual(candidate["deep_validation"]["metrics"]["valid_closed_trades"], 40)
        self.assertEqual(len(non_candidate["position_history"]["rows"]), 20)
    def test_deep_validation_reuses_first_page_size_for_all_exchange_cursors(self):
        from Src.Engines.AutonomousTechnicalAnalyst.kopyon_multi_source_audit import (
            DEFAULT_HISTORY_PAGE_ROWS,
            deep_validate_tier_a_candidates,
        )

        self.assertEqual(DEFAULT_HISTORY_PAGE_ROWS, 20)
        affected_sources = (
            "okx-copy-trading",
            "bybit-copy-trading",
            "gate-copy-trading",
            "bingx-copy-trading",
        )
        first_rows = [{
            "positionId": str(index),
            "status": "CLOSED",
            "pnlCurrency": "USDT",
            "leverage": 3,
            "closedAt": 20000 - index,
            "netPnl": 2 if index < 15 else -1,
        } for index in range(20)]
        next_rows = [{
            "positionId": str(index),
            "status": "CLOSED",
            "pnlCurrency": "USDT",
            "leverage": 3,
            "closedAt": 10000 - index,
            "netPnl": 1,
        } for index in range(20, 40)]

        for source in affected_sources:
            with self.subTest(source=source):
                class PagingClient:
                    def __init__(self):
                        self.calls = []

                    def get(self, requested_source, endpoint, params=None):
                        self.calls.append((requested_source, endpoint, params))
                        return {"positions": next_rows, "nextCursor": None}

                client = PagingClient()
                candidate = {
                    "source": source,
                    "trader_id": "tier-a-1",
                    "position_history": {"hidden": False, "rows": list(first_rows)},
                    "position_history_response": {"data": {"nextCursor": "cursor-1"}},
                    "copy_quality_assessment": {"tier": "A"},
                    "leaderboard": {
                        "winRate": 0.75,
                        "maxDrawdown": 0.1,
                        "sharpeRatio": 2,
                        "copierPnl": 5,
                        "copiers": 2,
                    },
                    "open_positions_response": {
                        "ok": True,
                        "data": {"hidden": False, "positions": []},
                    },
                }
                deep_validate_tier_a_candidates(
                    client,
                    [{"source": source, "traders": [candidate]}],
                    max_trades=40,
                )

                self.assertEqual(len(client.calls), 1)
                self.assertEqual(client.calls[0][1], "positionHistory")
                self.assertEqual(client.calls[0][2]["rows"], DEFAULT_HISTORY_PAGE_ROWS)
                self.assertEqual(candidate["deep_validation"]["metrics"]["valid_closed_trades"], 40)
                self.assertTrue(candidate["deep_validation"]["complete"])

    def test_default_request_budget_covers_eight_exchange_sample(self):
        from Src.Engines.AutonomousTechnicalAnalyst.kopyon_multi_source_audit import DEFAULT_MAX_API_REQUESTS
        self.assertEqual(DEFAULT_MAX_API_REQUESTS, 1100)


    def test_quality_watchlist_uses_deep_reassessment_tier_and_entry_status(self):
        report = {
            "sources": [{
                "source": "bingx-copy-trading",
                "label": "BingX Copy Trading",
                "traders": [
                    {
                        "trader_id": "DOWNGRADED_C",
                        "name": "Deep Tier C",
                        "copy_quality_assessment": {
                            "tier": "A", "entry_ready": True, "entry_ready_positions": [{"symbol": "BTCUSDT"}],
                        },
                        "deep_validation": {
                            "reassessed_tier": "C",
                            "reassessed_assessment": {
                                "tier": "C", "entry_ready": False, "entry_ready_positions": [],
                                "quality_rejection_reasons": ["deep_history_failed"],
                            },
                        },
                    },
                    {
                        "trader_id": "DOWNGRADED_B",
                        "name": "Deep Tier B",
                        "copy_quality_assessment": {"tier": "A", "entry_ready": True},
                        "deep_validation": {
                            "reassessed_tier": "B",
                            "reassessed_assessment": {
                                "tier": "B", "entry_ready": True, "entry_ready_positions": [{"symbol": "ETHUSDT"}],
                            },
                        },
                    },
                    {
                        "trader_id": "RETAINED_A",
                        "name": "Deep Tier A",
                        "copy_quality_assessment": {"tier": "A", "entry_ready": False},
                        "deep_validation": {
                            "reassessed_tier": "A",
                            "reassessed_assessment": {
                                "tier": "A", "entry_ready": True, "entry_ready_positions": [{"symbol": "SOLUSDT"}],
                            },
                        },
                    },
                ],
            }],
        }

        watchlist = build_quality_watchlist(report)
        by_id = {item["trader_id"]: item for item in watchlist["candidates"]}

        self.assertNotIn("DOWNGRADED_C", by_id)
        self.assertEqual(by_id["DOWNGRADED_B"]["tier"], "B")
        self.assertFalse(by_id["DOWNGRADED_B"]["entry_ready"])
        self.assertEqual(by_id["DOWNGRADED_B"]["watchlist_status"], "WATCHLIST_ONLY")
        self.assertEqual(by_id["RETAINED_A"]["tier"], "A")
        self.assertTrue(by_id["RETAINED_A"]["entry_ready"])
        self.assertEqual(by_id["RETAINED_A"]["entry_ready_positions"][0]["symbol"], "SOLUSDT")


    @patch("Src.Engines.AutonomousTechnicalAnalyst.kopyon_multi_source_audit.time.sleep")
    def test_repeated_429_opens_circuit_and_stops_burning_request_budget(self, _):
        session = Mock()
        response = Mock()
        response.status_code = 429
        response.headers = {"Retry-After": "1"}
        response.raise_for_status.side_effect = requests.HTTPError("429 Too Many Requests")
        session.get.return_value = response
        client = KopyonAuditClient("test-key", session=session, max_requests=10)

        with self.assertRaisesRegex(Exception, "retry suppressed and circuit opened"):
            client.get("okx-copy-trading", "openPositions", {"traderId": "1"})

        self.assertEqual(client.request_count, 1)
        with self.assertRaisesRegex(Exception, "rate-limit circuit is open"):
            client.get("binance-copy-trading", "openPositions", {"traderId": "2"})
        self.assertEqual(client.request_count, 1)
        self.assertEqual(session.get.call_count, 1)



if __name__ == "__main__":
    unittest.main()
