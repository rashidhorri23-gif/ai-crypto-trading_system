import unittest
from datetime import datetime, timezone

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_top10_position_watcher import evaluate_open_position, run_top10_watcher


class FakeClient:
    def __init__(self, responses):
        self.responses = responses
        self.request_count = 0
        self.max_requests = 10
        self.budget_exhausted = False

    def get(self, source, endpoint, params=None):
        self.request_count += 1
        response = self.responses.get((source, params["traderId"]))
        if isinstance(response, Exception):
            raise response
        return response or {"hidden": False, "positions": []}


class KopyonTop10WatcherTests(unittest.TestCase):
    def test_tier_a_positive_roi_below_twenty_and_leverage_ten_is_candidate(self):
        result = evaluate_open_position({
            "symbol": "BTCUSDT", "side": "LONG", "size": 0.01,
            "leverage": 10, "roi": 0.19, "pnlCurrency": "USDT", "markPrice": 90000,
        }, "A")
        self.assertTrue(result["entry_candidate"])
        self.assertEqual(result["status"], "ENTRY_CANDIDATE")

    def test_negative_roi_is_alert_only(self):
        result = evaluate_open_position({
            "symbol": "ETHUSDT", "side": "SHORT", "size": 1,
            "leverage": 3, "roi": -0.05, "pnlCurrency": "USDT", "markPrice": 3000,
        }, "A")
        self.assertFalse(result["entry_candidate"])
        self.assertEqual(result["alert"]["status"], "OPEN_POSITION_IN_LOSS")

    def test_twenty_percent_and_eleven_x_are_rejected(self):
        at_twenty = evaluate_open_position({
            "symbol": "BTCUSDT", "side": "LONG", "size": 1,
            "leverage": 10, "roi": 0.20, "pnlCurrency": "USDT", "markPrice": 90000,
        }, "A")
        at_eleven = evaluate_open_position({
            "symbol": "BTCUSDT", "side": "LONG", "size": 1,
            "leverage": 11, "roi": 0.10, "pnlCurrency": "USDT", "markPrice": 90000,
        }, "A")
        self.assertFalse(at_twenty["entry_candidate"])
        self.assertIn("roi_at_or_above_20_percent", at_twenty["rejection_reasons"])
        self.assertFalse(at_eleven["entry_candidate"])
        self.assertIn("leverage_above_10x", at_eleven["rejection_reasons"])

    def test_tier_b_is_watchlist_only(self):
        result = evaluate_open_position({
            "symbol": "BTCUSDT", "side": "LONG", "size": 1,
            "leverage": 2, "roi": 0.05, "pnlCurrency": "USDT", "markPrice": 90000,
        }, "B")
        self.assertFalse(result["entry_candidate"])
        self.assertIn("tier_b_watchlist_only", result["rejection_reasons"])

    def test_watcher_polls_at_most_ten_and_reports_visible_snapshots(self):
        watchlist = {"candidates": [
            {"candidate_id": f"test:T{i}", "source": "test-source",
             "trader_id": str(i), "name": f"Trader {i}", "tier": "A", "rank": i + 1}
            for i in range(10)
        ]}
        responses = {
            ("test-source", "0"): {"hidden": False, "positions": [{
                "symbol": "BTCUSDT", "side": "LONG", "size": 0.1,
                "leverage": 3, "roi": 0.05, "pnlCurrency": "USDT", "markPrice": 90000,
            }]},
            ("test-source", "1"): {"hidden": False, "positions": [{
                "symbol": "ETHUSDT", "side": "SHORT", "size": 1,
                "leverage": 2, "roi": -0.02, "pnlCurrency": "USDT", "markPrice": 3000,
            }]},
        }
        client = FakeClient(responses)
        report = run_top10_watcher(client, watchlist, observed_at=datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(client.request_count, 10)
        self.assertEqual(report["selected_trader_count"], 10)
        self.assertEqual(report["summary"]["entry_candidates"], 1)
        self.assertEqual(report["summary"]["loss_alerts"], 1)
        self.assertTrue(report["safety"]["read_only"])
        self.assertEqual(report["safety"]["paper_trades_opened"], 0)

    def test_watcher_rejects_more_than_ten_candidates(self):
        with self.assertRaises(ValueError):
            run_top10_watcher(FakeClient({}), {"candidates": [{"trader_id": str(i)} for i in range(11)]})


if __name__ == "__main__":
    unittest.main()
