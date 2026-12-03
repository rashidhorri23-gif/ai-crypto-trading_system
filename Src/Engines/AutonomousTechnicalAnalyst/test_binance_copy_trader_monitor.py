import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from Src.Engines.AutonomousTechnicalAnalyst.binance_copy_trader_monitor import (
    KopyonClient,
    compare_positions,
    run_monitor,
    select_top_traders,
    summarize_positions,
    summarize_history,
)


class FakeResponse:
    def raise_for_status(self):
        return None

    def json(self):
        return {"data": {"traders": [{"traderId": "A"}]}}


class FakeSession:
    def __init__(self):
        self.request = None

    def get(self, url, headers, params, timeout):
        self.request = {
            "url": url,
            "headers": headers,
            "params": params,
            "timeout": timeout,
        }
        return FakeResponse()


class RetryResponse:
    def __init__(self, status_code):
        self.status_code = status_code
        self.headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return {"data": {"traders": [{"traderId": "A"}]}}


class RetrySession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def get(self, url, headers, params, timeout):
        self.calls += 1
        return self.responses.pop(0)


class FakeClient:
    def __init__(self):
        self.calls = []

    def get_ranked_traders(self, period):
        self.calls.append(("ranking", period))
        if period == "30D":
            return [
                {"traderId": "A", "name": "Alpha", "sharpeRatio": 2.5,
                 "maxDrawdown": 0.10, "copierPnl": 100, "winRate": 0.7},
                {"traderId": "B", "name": "Beta", "sharpeRatio": 1.8,
                 "maxDrawdown": 0.20, "copierPnl": 50, "winRate": 0.6},
            ]
        return [
            {"traderId": "B", "name": "Beta", "sharpeRatio": 2.0,
             "maxDrawdown": 0.20, "copierPnl": 50, "winRate": 0.6},
            {"traderId": "A", "name": "Alpha", "sharpeRatio": 2.2,
             "maxDrawdown": 0.10, "copierPnl": 100, "winRate": 0.7},
        ]

    def get_open_positions(self, trader_id):
        self.calls.append(("positions", trader_id))
        return {"positions": [], "hidden": True}

    def get_trader_profile(self, trader_id):
        self.calls.append(("profile", trader_id))
        return {
            "traderId": trader_id,
            "name": "Alpha",
            "sourceDetails": {
                "status": "ACTIVE",
                "marketType": "UM",
                "type": "PRIVATE",
                "positionsShared": False,
                "currency": "USDT",
            },
        }

    def get_position_history(self, trader_id, rows=20, sort_by="closed"):
        self.calls.append(("history", trader_id, rows, sort_by))
        return {
            "positions": [{
                "positionId": f"{trader_id}-P1",
                "symbol": "BTCUSDT",
                "side": "LONG",
                "status": "CLOSED",
                "grossPnl": 12.5,
                "pnlCurrency": "USDT",
            }],
            "total": 1,
        }


class BinanceCopyTraderMonitorTests(unittest.TestCase):
    def test_kopyon_ranking_uses_supported_page_size_and_auth_header(self):
        session = FakeSession()
        client = KopyonClient("test-key", session=session)

        traders = client.get_ranked_traders("30D")

        self.assertEqual(traders, [{"traderId": "A"}])
        self.assertEqual(session.request["params"]["rows"], 20)
        self.assertEqual(session.request["params"]["page"], 1)
        self.assertEqual(session.request["params"]["period"], "30D")
        self.assertEqual(session.request["headers"]["X-API-KEY"], "test-key")
        self.assertTrue(session.request["url"].endswith("/traders"))

    def test_kopyon_retries_transient_service_unavailable(self):
        session = RetrySession([RetryResponse(503), RetryResponse(200)])
        client = KopyonClient("test-key", session=session)

        with patch(
            "Src.Engines.AutonomousTechnicalAnalyst.binance_copy_trader_monitor.time.sleep"
        ) as sleep:
            traders = client.get_ranked_traders("30D")

        self.assertEqual(traders, [{"traderId": "A"}])
        self.assertEqual(session.calls, 2)
        sleep.assert_called_once_with(2)

    def test_selection_blends_periods_and_filters_risk(self):
        selected = select_top_traders(
            [
                {"traderId": "A", "sharpeRatio": 2, "maxDrawdown": 0.1, "copierPnl": 10},
                {"traderId": "B", "sharpeRatio": 1, "maxDrawdown": 0.7, "copierPnl": 10},
            ],
            [
                {"traderId": "A", "sharpeRatio": 2, "maxDrawdown": 0.1, "copierPnl": 10},
                {"traderId": "B", "sharpeRatio": 1, "maxDrawdown": 0.7, "copierPnl": 10},
            ],
        )
        self.assertEqual([item["trader_id"] for item in selected], ["A"])

    def test_selection_diagnostics_explain_rejections(self):
        selected, diagnostics = select_top_traders(
            [
                {"traderId": "A", "sharpeRatio": 2.0, "maxDrawdown": 0.10, "copierPnl": 10},
                {"traderId": "B", "sharpeRatio": 0.0, "maxDrawdown": 0.10, "copierPnl": 10},
                {"traderId": "C", "sharpeRatio": 1.0, "maxDrawdown": 0.70, "copierPnl": 10},
                {"traderId": "D", "sharpeRatio": 1.0, "maxDrawdown": 0.10, "copierPnl": -1},
                {"name": "Missing ID", "sharpeRatio": 1.0},
            ],
            [],
            return_diagnostics=True,
        )
        self.assertEqual([item["trader_id"] for item in selected], ["A"])
        self.assertEqual(diagnostics["ranking_rows_30d"], 5)
        self.assertEqual(diagnostics["missing_trader_id_rows"], 1)
        self.assertEqual(diagnostics["unique_candidates"], 4)
        self.assertEqual(diagnostics["rejected_nonpositive_sharpe"], 1)
        self.assertEqual(diagnostics["rejected_drawdown_over_50pct"], 1)
        self.assertEqual(diagnostics["rejected_nonpositive_copier_pnl"], 1)
        self.assertEqual(diagnostics["eligible_candidates"], 1)

    def test_kopyon_profile_and_history_endpoints_use_documented_parameters(self):
        session = FakeSession()
        client = KopyonClient("test-key", session=session)

        client.get_trader_profile("TRADER-1")
        self.assertTrue(session.request["url"].endswith("/traderProfile"))
        self.assertEqual(session.request["params"], {"traderId": "TRADER-1"})

        client.get_position_history("TRADER-1", rows=20, sort_by="closed")
        self.assertTrue(session.request["url"].endswith("/positionHistory"))
        self.assertEqual(
            session.request["params"],
            {"traderId": "TRADER-1", "rows": 20, "sortBy": "closed"},
        )

    def test_history_summary_reports_visibility_status_and_pnl(self):
        report = summarize_history({
            "positions": [
                {"positionId": "1", "status": "CLOSED", "grossPnl": 12.5,
                 "netPnl": 10.0, "pnlCurrency": "USDT"},
                {"positionId": "2", "status": "PARTIALLY_CLOSED", "grossPnl": -2.0,
                 "pnlCurrency": "USDT"},
            ],
            "total": 25,
            "nextCursor": "next-page",
        })
        self.assertFalse(report["history_hidden"])
        self.assertEqual(report["history_rows_fetched"], 2)
        self.assertEqual(report["history_total"], 25)
        self.assertTrue(report["history_has_more"])
        self.assertEqual(report["history_counts_by_status"]["CLOSED"], 1)
        self.assertEqual(report["history_pnl_by_currency"]["USDT"]["grossPnl"], 10.5)
        self.assertEqual(report["history_pnl_by_currency"]["USDT"]["netPnl"], 10.0)
        self.assertEqual(report["history_position_ids"], ["1", "2"])

    def test_history_summary_preserves_hidden_flag(self):
        report = summarize_history({"positions": [], "hidden": True})
        self.assertTrue(report["history_hidden"])
        self.assertEqual(report["history_rows_fetched"], 0)

    def test_position_summary_reports_unrealized_pnl_by_currency(self):
        report = summarize_positions([
            {"symbol": "BTCUSDT", "side": "LONG", "unrealizedPnl": 12.5, "pnlCurrency": "USDT"},
            {"symbol": "ETHUSDT", "side": "SHORT", "unrealizedPnl": -2.0, "pnlCurrency": "USDT"},
            {"symbol": "BNBUSDT", "side": "LONG", "unrealizedPnl": 1.0, "pnlCurrency": "BNB"},
        ])
        self.assertEqual(report["open_position_count"], 3)
        self.assertEqual(report["unrealized_pnl_by_currency"]["USDT"], 10.5)
        self.assertEqual(report["unrealized_pnl_by_currency"]["BNB"], 1.0)

    def test_hidden_snapshot_does_not_generate_false_closures(self):
        old = {"BTCUSDT:LONG": {"symbol": "BTCUSDT", "side": "LONG", "size": 1}}
        self.assertEqual(compare_positions(old, {}, hidden=True), [])

    def test_position_changes_are_detected(self):
        old = {"BTCUSDT:LONG": {"symbol": "BTCUSDT", "side": "LONG", "size": 1}}
        increased = {"BTCUSDT:LONG": {"symbol": "BTCUSDT", "side": "LONG", "size": 2}}
        events = compare_positions(old, increased)
        self.assertEqual([event[0] for event in events], ["INCREASED"])
        events = compare_positions(increased, {})
        self.assertEqual([event[0] for event in events], ["CLOSED"])

    def test_profile_and_history_are_not_polled_again_same_utc_day(self):
        client = FakeClient()
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            run_monitor(client=client, state_path=state_path, notify=False)
            run_monitor(client=client, state_path=state_path, notify=False)

        self.assertEqual(len([call for call in client.calls if call[0] == "profile"]), 2)
        self.assertEqual(len([call for call in client.calls if call[0] == "history"]), 2)
        self.assertEqual(len([call for call in client.calls if call[0] == "positions"]), 4)

    def test_first_run_baselines_without_false_open_alerts(self):
        client = FakeClient()
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            state, messages = run_monitor(client=client, state_path=state_path, notify=False)
            self.assertTrue(state["initialized"])
            self.assertEqual(messages, [])
            self.assertEqual(len([call for call in client.calls if call[0] == "positions"]), 2)
            self.assertEqual(len([call for call in client.calls if call[0] == "profile"]), 2)
            self.assertEqual(len([call for call in client.calls if call[0] == "history"]), 2)
            self.assertTrue(state["traders"]["A"]["diagnostics"]["profile"]["positions_shared"] is False)
            self.assertEqual(
                state["traders"]["A"]["diagnostics"]["history"]["history_pnl_by_currency"]["USDT"]["grossPnl"],
                12.5,
            )


if __name__ == "__main__":
    unittest.main()
