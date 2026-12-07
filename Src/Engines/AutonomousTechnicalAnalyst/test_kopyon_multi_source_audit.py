import tempfile
import unittest
from pathlib import Path

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_multi_source_audit import (
    SOURCE_CONFIGS,
    _find_exit_fields,
    _position_summary,
    audit_source,
    summarize_source,
    build_markdown_report,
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
            (source, "traderProfile"): {"traderId": "T1", "name": "Trader One"},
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


if __name__ == "__main__":
    unittest.main()
