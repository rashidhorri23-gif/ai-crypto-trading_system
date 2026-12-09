import unittest
from datetime import datetime, timezone

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_trader_activity_history import (
    _new_ledger,
    collect_trader_activity,
    history_poll_due,
    _normalized_history_fields,
    _event_key,
)


class FakeClient:
    def __init__(self, responses):
        self.responses = responses
        self.request_count = 0
        self.max_requests = 10

    def get(self, source, endpoint, params=None):
        self.request_count += 1
        self.asserted_endpoint = endpoint
        value = self.responses.get((source, params["traderId"]), {"hidden": False, "positions": []})
        if isinstance(value, Exception):
            raise value
        return value


class KopyonTraderActivityHistoryTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        self.watchlist = {"candidates": [{
            "source": "binance-copy-trading",
            "trader_id": "trader-1",
            "name": "Trader One",
            "rank": 1,
        }]}
        self.row = {
            "positionId": "position-1",
            "symbol": "BTCUSDT",
            "side": "SHORT",
            "status": "CLOSED",
            "leverage": 3,
            "entryPrice": 90000,
            "closePrice": 88000,
            "openedAt": 1796720000,
            "closedAt": 1796723600,
            "netPnl": 12.5,
            "pnlCurrency": "USDT",
        }

    def test_history_poll_interval_limits_requests_to_once_per_day(self):
        first = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        after_23h = datetime(2026, 12, 9, 11, 0, tzinfo=timezone.utc)
        after_24h = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(history_poll_due(None, first, 24))
        self.assertFalse(history_poll_due(first.isoformat(), after_23h, 24))
        self.assertTrue(history_poll_due(first.isoformat(), after_24h, 24))

    def test_first_poll_seeds_history_without_false_new_trade_alerts(self):
        client = FakeClient({("binance-copy-trading", "trader-1"): {
            "hidden": False, "positions": [self.row],
        }})
        report, ledger = collect_trader_activity(client, self.watchlist, _new_ledger(), self.now)
        self.assertEqual(report["summary"]["rows_fetched"], 1)
        self.assertEqual(report["summary"]["new_events_since_previous_poll"], 0)
        self.assertFalse(ledger["events"][0]["new_since_tracking_started"])
        self.assertEqual(ledger["events"][0]["pnl_basis"], "net")

    def test_second_poll_deduplicates_and_updates_closed_position(self):
        ledger = _new_ledger()
        first = FakeClient({("binance-copy-trading", "trader-1"): {
            "hidden": False, "positions": [dict(self.row, status="OPEN", closePrice=None, closedAt=None, netPnl=None)],
        }})
        _, ledger = collect_trader_activity(first, self.watchlist, ledger, self.now)
        second_time = datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc)
        second = FakeClient({("binance-copy-trading", "trader-1"): {
            "hidden": False, "positions": [self.row],
        }})
        report, ledger = collect_trader_activity(second, self.watchlist, ledger, second_time)
        self.assertEqual(len(ledger["events"]), 1)
        self.assertEqual(report["summary"]["updated_events"], 1)
        self.assertEqual(ledger["events"][0]["status"], "CLOSED")
        self.assertEqual(ledger["events"][0]["pnl"], 12.5)

    def test_new_position_after_baseline_is_counted_once(self):
        ledger = _new_ledger()
        empty = FakeClient({})
        _, ledger = collect_trader_activity(empty, self.watchlist, ledger, self.now)
        later_row = dict(
            self.row,
            positionId="position-2",
            openedAt=1796733000,
            closedAt=1796733600,
        )
        client = FakeClient({("binance-copy-trading", "trader-1"): {
            "hidden": False, "positions": [later_row],
        }})
        report, ledger = collect_trader_activity(
            client, self.watchlist, ledger,
            datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(report["summary"]["new_events_since_previous_poll"], 1)
        self.assertTrue(ledger["events"][0]["new_since_tracking_started"])


    def test_bybit_history_aliases_normalize_status_prices_pnl_and_millisecond_time(self):
        row = {
            "symbol": "ZETAUSDT",
            "side": "LONG",
            "avgEntryPrice": "0.07274168",
            "avgClosePrice": "0.06575262",
            "closeTime": 1796812800000,
            "openTime": 1796809200000,
            "realizedPnl": "-1.25",
            "settleCoin": "USDT",
            "qty": "100",
        }
        fields = _normalized_history_fields(row)
        self.assertEqual(fields["status"], "CLOSED")
        self.assertEqual(fields["entry_price"], "0.07274168")
        self.assertEqual(fields["close_price"], "0.06575262")
        self.assertEqual(fields["pnl"], "-1.25")
        self.assertEqual(fields["pnl_basis"], "gross")
        self.assertEqual(fields["pnl_currency"], "USDT")
        self.assertEqual(fields["opened_at"], 1796809200000)

    def test_bybit_explicit_net_pnl_alias_is_labeled_net(self):
        fields = _normalized_history_fields({
            "symbol": "ZETAUSDT",
            "side": "LONG",
            "netProfit": "-0.42",
            "sourceDetails": {"settleCoin": "USDT"},
        })
        self.assertEqual(fields["pnl"], "-0.42")
        self.assertEqual(fields["pnl_basis"], "net")
        self.assertEqual(fields["pnl_currency"], "USDT")

    def test_bybit_missing_status_and_pnl_are_explicitly_unknown(self):
        fields = _normalized_history_fields({
            "symbol": "ZETAUSDT",
            "side": "LONG",
            "avgEntryPrice": "0.07",
        })
        self.assertEqual(fields["status"], "UNKNOWN")
        self.assertIsNone(fields["pnl"])
        self.assertIsNone(fields["pnl_basis"])


    def test_bybit_rows_without_position_ids_use_price_fields_to_avoid_collisions(self):
        first = {
            "symbol": "ZETAUSDT", "side": "LONG",
            "avgEntryPrice": "0.07274168", "avgClosePrice": "0.06575262",
        }
        second = {
            "symbol": "ZETAUSDT", "side": "LONG",
            "avgEntryPrice": "0.07236571", "avgClosePrice": "0.06575263",
        }
        self.assertNotEqual(
            _event_key("bybit-copy-trading", "red-shark", first),
            _event_key("bybit-copy-trading", "red-shark", second),
        )

    def test_hidden_and_api_error_are_not_reported_as_empty_history(self):
        watchlist = {"candidates": [
            {"source": "a", "trader_id": "1"},
            {"source": "b", "trader_id": "2"},
        ]}
        client = FakeClient({
            ("a", "1"): {"hidden": True, "positions": []},
            ("b", "2"): RuntimeError("unavailable"),
        })
        report, _ = collect_trader_activity(client, watchlist, _new_ledger(), self.now)
        self.assertEqual(report["summary"]["hidden_histories"], 1)
        self.assertEqual(report["summary"]["api_errors"], 1)


if __name__ == "__main__":
    unittest.main()
