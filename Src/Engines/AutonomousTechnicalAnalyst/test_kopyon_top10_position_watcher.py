import unittest
from unittest.mock import Mock, patch
from datetime import datetime, timezone

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_top10_position_watcher import (
    PAPER_MARGIN_USDT,
    _new_ledger,
    fetch_okx_mark_prices,
    _paper_roi,
    evaluate_open_position,
    run_top10_watcher,
)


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


class KopyonPaperTradingTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        self.position = {
            "positionId": "p-1", "symbol": "BTCUSDT", "side": "LONG",
            "size": 0.1, "leverage": 3, "roi": 0.05,
            "pnlCurrency": "USDT", "entryPrice": 91000, "markPrice": 90000,
        }
        self.watchlist = {"candidates": [{
            "candidate_id": "test:T1", "source": "test-source",
            "trader_id": "1", "name": "Trader 1", "tier": "A", "rank": 1,
        }]}
        self.client = FakeClient({("test-source", "1"): {"hidden": False, "positions": [self.position]}})

    @patch("Src.Engines.AutonomousTechnicalAnalyst.kopyon_top10_position_watcher.requests.get")
    def test_mark_prices_use_okx_public_mark_price_endpoint(self, mock_get):
        response = Mock()
        response.json.return_value = {
            "code": "0",
            "data": [
                {"instId": "BTC-USDT-SWAP", "markPx": "90000.5"},
                {"instId": "ETH-USDT-SWAP", "markPx": "3000.25"},
                {"instId": "BTC-USDC-SWAP", "markPx": "90100"},
            ],
        }
        mock_get.return_value = response
        prices = fetch_okx_mark_prices()
        mock_get.assert_called_once_with(
            "https://www.okx.com/api/v5/public/mark-price",
            params={"instType": "SWAP"},
            timeout=15,
        )
        self.assertEqual(prices, {
            "BTC-USDT-SWAP": 90000.5,
            "ETH-USDT-SWAP": 3000.25,
        })

    def test_tier_a_positive_roi_below_twenty_and_leverage_ten_is_candidate(self):
        result = evaluate_open_position({
            "symbol": "BTCUSDT", "side": "LONG", "size": 0.01,
            "leverage": 10, "roi": 0.19, "pnlCurrency": "USDT", "markPrice": 90000,
        }, "A")
        self.assertTrue(result["entry_candidate"])

    def test_negative_roi_is_alert_only(self):
        result = evaluate_open_position({
            "symbol": "ETHUSDT", "side": "SHORT", "size": 1,
            "leverage": 3, "roi": -0.05, "pnlCurrency": "USDT", "entryPrice": 91000, "markPrice": 90000,
        }, "A")
        self.assertFalse(result["entry_candidate"])
        self.assertFalse(result["paper_adoption_candidate"])
        self.assertEqual(result["status"], "OPEN_POSITION_IN_LOSS")
        self.assertIn("loss_position_adoption_disabled", result["rejection_reasons"])
        self.assertEqual(result["alert"]["status"], "OPEN_POSITION_IN_LOSS")
        self.assertEqual(result["alert"]["entry_price"], 91000)
        self.assertEqual(result["alert"]["mark_price"], 90000)
        self.assertEqual(result["entry_price"], 91000)


    def test_negative_roi_position_is_alerted_but_never_adopted(self):
        losing_position = {
            "positionId": "loss-1", "symbol": "EDENUSDT", "side": "SHORT",
            "size": 1000, "leverage": 10, "roi": -0.278,
            "pnlCurrency": "USDT", "entryPrice": 0.08168046, "markPrice": 0.08395,
            "openedAt": "2026-12-08T10:00:00Z",
        }
        client = FakeClient({
            ("test-source", "1"): {"hidden": False, "positions": [losing_position]}
        })
        ledger = _new_ledger()
        report = run_top10_watcher(
            client, self.watchlist, observed_at=self.now, ledger=ledger,
            mark_prices={"EDEN-USDT-SWAP": 0.08395},
        )
        self.assertEqual(report["summary"]["paper_trades_opened_this_run"], 0)
        self.assertEqual(report["summary"]["paper_loss_positions_adopted_this_run"], 0)
        self.assertEqual(ledger["trades"], [])
        position_result = report["traders"][0]["positions"][0]
        self.assertFalse(position_result["entry_candidate"])
        self.assertFalse(position_result["paper_adoption_candidate"])
        self.assertEqual(position_result["paper_trade_action"], "LOSS_POSITION_ADOPTION_DISABLED")
        self.assertAlmostEqual(position_result["alert"]["roi_percent"], -27.8, places=8)

    def test_only_one_open_trade_per_trader_symbol_and_side(self):
        positions = [
            {**self.position, "positionId": f"btc-{i}", "roi": 0.05 + i * 0.01}
            for i in range(3)
        ]
        client = FakeClient({("test-source", "1"): {"hidden": False, "positions": positions}})
        ledger = _new_ledger()
        report = run_top10_watcher(
            client, self.watchlist, self.now, ledger, {"BTC-USDT-SWAP": 90000}
        )
        self.assertEqual(report["summary"]["paper_trades_opened_this_run"], 1)
        self.assertEqual(report["summary"]["paper_entries_blocked_symbol_side_limit"], 2)
        self.assertEqual(len([x for x in ledger["trades"] if x["status"] == "OPEN"]), 1)

    def test_open_margin_is_capped_at_two_hundred_usdt_per_trader(self):
        positions = [
            {**self.position, "positionId": "btc-1", "symbol": "BTCUSDT"},
            {**self.position, "positionId": "eth-1", "symbol": "ETHUSDT"},
            {**self.position, "positionId": "ltc-1", "symbol": "LTCUSDT"},
        ]
        client = FakeClient({("test-source", "1"): {"hidden": False, "positions": positions}})
        ledger = _new_ledger()
        report = run_top10_watcher(
            client, self.watchlist, self.now, ledger,
            {"BTC-USDT-SWAP": 90000, "ETH-USDT-SWAP": 3000, "LTC-USDT-SWAP": 100},
        )
        self.assertEqual(report["summary"]["paper_trades_opened_this_run"], 2)
        self.assertEqual(report["summary"]["paper_entries_blocked_trader_margin_limit"], 1)
        open_margin = sum(x["margin_usdt"] for x in ledger["trades"] if x["status"] == "OPEN")
        self.assertEqual(open_margin, 200.0)

    def test_negative_roi_tier_b_position_is_not_adopted(self):
        result = evaluate_open_position({
            "symbol": "ETHUSDT", "side": "SHORT", "size": 1,
            "leverage": 3, "roi": -0.05, "pnlCurrency": "USDT", "markPrice": 3000,
        }, "B")
        self.assertFalse(result["paper_adoption_candidate"])
        self.assertIn("tier_b_watchlist_only", result["rejection_reasons"])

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

    def test_paper_trade_opens_with_fixed_margin_and_source_leverage(self):
        ledger = _new_ledger()
        report = run_top10_watcher(
            self.client, self.watchlist, observed_at=self.now,
            ledger=ledger, mark_prices={"BTC-USDT-SWAP": 90000},
        )
        trade = ledger["trades"][0]
        self.assertEqual(report["summary"]["paper_trades_opened_this_run"], 1)
        self.assertEqual(trade["margin_usdt"], PAPER_MARGIN_USDT)
        self.assertEqual(trade["leverage"], 3)
        self.assertEqual(trade["notional_usdt"], 300)
        self.assertEqual(trade["entry_price"], 90000)
        self.assertEqual(trade["status"], "OPEN")

    def test_duplicate_snapshot_does_not_open_duplicate_trade(self):
        ledger = _new_ledger()
        prices = {"BTC-USDT-SWAP": 90000}
        run_top10_watcher(self.client, self.watchlist, self.now, ledger, prices)
        report = run_top10_watcher(self.client, self.watchlist, self.now, ledger, prices)
        self.assertEqual(len(ledger["trades"]), 1)
        self.assertEqual(report["summary"]["paper_trades_opened_this_run"], 0)

    def test_long_trade_closes_at_take_profit_and_short_roi_is_directional(self):
        ledger = _new_ledger()
        run_top10_watcher(self.client, self.watchlist, self.now, ledger, {"BTC-USDT-SWAP": 90000})
        report = run_top10_watcher(
            FakeClient({}), {"candidates": []},
            datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc),
            ledger, {"BTC-USDT-SWAP": 99000},
        )
        self.assertEqual(ledger["trades"][0]["status"], "CLOSED_TAKE_PROFIT")
        self.assertEqual(report["summary"]["paper_trades_closed_this_run"], 1)
        self.assertAlmostEqual(ledger["trades"][0]["exit_roi_percent"], 30.0)
        self.assertAlmostEqual(_paper_roi(100, 90, 2, "SHORT"), 0.20)

    def test_trade_closes_at_stop_loss_even_when_trader_not_in_watchlist(self):
        ledger = _new_ledger()
        run_top10_watcher(self.client, self.watchlist, self.now, ledger, {"BTC-USDT-SWAP": 90000})
        report = run_top10_watcher(
            FakeClient({}), {"candidates": []},
            datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc),
            ledger, {"BTC-USDT-SWAP": 84000},
        )
        self.assertEqual(ledger["trades"][0]["status"], "CLOSED_STOP_LOSS")
        self.assertEqual(report["summary"]["paper_trades_closed_this_run"], 1)

    def test_profile_visibility_metadata_is_reported_without_changing_snapshot_logic(self):
        watchlist = {"candidates": [{
            "candidate_id": "test:T1", "source": "test-source",
            "trader_id": "1", "name": "Trader 1", "tier": "A", "rank": 1,
            "profile_visibility": {
                "kind": "CLASSIC", "days_active": 120, "positions_hidden": True,
            },
        }]}
        client = FakeClient({
            ("test-source", "1"): {"hidden": True, "positions": [], "hiddenPositions": 3}
        })
        report = run_top10_watcher(
            client, watchlist, observed_at=self.now, ledger=_new_ledger(),
            mark_prices={"BTC-USDT-SWAP": 90000},
        )
        trader = report["traders"][0]
        self.assertEqual(trader["profile_visibility_status"], "HIDDEN")
        self.assertEqual(trader["profile_visibility"]["kind"], "CLASSIC")
        self.assertEqual(trader["portfolio_visibility_status"], "HIDDEN")
        self.assertEqual(trader["snapshot_status"], "PORTFOLIO_HIDDEN")
        self.assertEqual(trader["hidden_position_count"], 3)
        self.assertEqual(report["summary"]["entry_candidates"], 0)
        self.assertEqual(report["summary"]["paper_trades_opened_this_run"], 0)

    def test_missing_profile_metadata_is_not_confused_with_live_portfolio_visibility(self):
        client = FakeClient({
            ("test-source", "1"): {"hidden": False, "positions": []}
        })
        report = run_top10_watcher(
            client, self.watchlist, observed_at=self.now, ledger=_new_ledger(),
            mark_prices={},
        )
        trader = report["traders"][0]
        self.assertEqual(trader["profile_visibility_status"], "NOT_PROVIDED_BY_WATCHLIST")
        self.assertEqual(trader["portfolio_visibility_status"], "VISIBLE")
        self.assertEqual(trader["snapshot_status"], "VISIBLE")

    def test_api_error_marks_live_portfolio_visibility_unavailable(self):
        client = FakeClient({("test-source", "1"): RuntimeError("temporary failure")})
        report = run_top10_watcher(
            client, self.watchlist, observed_at=self.now, ledger=_new_ledger(),
            mark_prices={},
        )
        trader = report["traders"][0]
        self.assertEqual(trader["profile_visibility_status"], "NOT_PROVIDED_BY_WATCHLIST")
        self.assertEqual(trader["portfolio_visibility_status"], "UNAVAILABLE")
        self.assertEqual(trader["snapshot_status"], "API_ERROR")

    def test_watcher_polls_at_most_ten_and_reports_alerts(self):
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
        report = run_top10_watcher(client, {"candidates": [
            {"candidate_id": f"test:T{i}", "source": "test-source",
             "trader_id": str(i), "name": f"Trader {i}", "tier": "A", "rank": i + 1}
            for i in range(10)
        ]}, observed_at=self.now, ledger=_new_ledger(), mark_prices={})
        self.assertEqual(client.request_count, 10)
        self.assertEqual(report["summary"]["loss_alerts"], 1)
        self.assertTrue(report["safety"]["paper_trading_enabled"])
        self.assertFalse(report["safety"]["real_exchange_orders_placed"])


if __name__ == "__main__":
    unittest.main()
