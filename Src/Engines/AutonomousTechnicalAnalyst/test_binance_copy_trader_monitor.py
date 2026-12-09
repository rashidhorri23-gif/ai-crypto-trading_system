import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import requests

from Src.Engines.AutonomousTechnicalAnalyst.binance_copy_trader_monitor import (
    KopyonClient,
    compare_positions,
    add_untracked_detected_positions,
    run_monitor,
    select_top_traders,
    summarize_positions,
    summarize_history,
    summarize_performance,
    update_analytics_database,
    performance_refresh_due,
    selection_refresh_due,
    build_copy_trader_audit_report,
    select_history_backfill_traders,
    refresh_candidate_research_queue,
    select_candidate_research_target,
    merge_candidate_research_history,
    position_quality_rejection,
    filter_position_quality,
    historical_median_margin,
    initialize_paper_trading,
    create_paper_trade,
    update_paper_trade_mark,
    apply_paper_partial_close,
    close_paper_trade,
    paper_trading_summary,
    find_closed_history_position,
    save_state,
    _queue_telegram_alerts,
    _deliver_telegram_outbox,
    heartbeat_is_due,
    format_monitor_heartbeat,
)


class FakeResponse:
    def __init__(self, payload=None):
        self.payload = payload or {"data": {"traders": [{"traderId": "A"}]}}

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, payload=None):
        self.request = None
        self.payload = payload

    def get(self, url, headers, params, timeout):
        self.request = {
            "url": url,
            "headers": headers,
            "params": params,
            "timeout": timeout,
        }
        return FakeResponse(self.payload)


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

    def get_performance(self, trader_id, period):
        self.calls.append(("performance", trader_id, period))
        return {"period": period, "roi": 0.12, "pnl": 120.0, "copierPnl": 80.0,
                "maxDrawdown": 0.08, "winRate": 0.65, "wins": 13, "trades": 20,
                "sharpeRatio": 2.1}

    def get_position_history(self, trader_id, rows=20, sort_by="closed", cursor=None):
        self.calls.append(("history", trader_id, rows, sort_by, cursor))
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
    def test_monitor_heartbeat_is_due_once_per_hour(self):
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(heartbeat_is_due(None, now))
        self.assertFalse(heartbeat_is_due("2026-12-07T11:30:00+00:00", now))
        self.assertTrue(heartbeat_is_due("2026-12-07T11:00:00+00:00", now))
        self.assertTrue(heartbeat_is_due("invalid-timestamp", now))

    def test_monitor_heartbeat_reports_visibility_and_paper_status(self):
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        message = format_monitor_heartbeat(
            [{"trader_id": "A"}, {"trader_id": "B"}],
            {
                "A": {"hidden": False, "positions": {"p1": {}, "p2": {}}},
                "B": {"hidden": True, "positions": {}},
            },
            {
                "status": "RUNNING",
                "closed_trades": 1,
                "open_trades": 2,
                "total_net_pnl_usdt": 3.25,
                "equity_usdt": 10003.25,
            },
            now,
            last_polled_trader="Alpha",
        )
        self.assertIn("Eligible traders: 2/10", message)
        self.assertIn("Visible open positions in stored snapshots: 2", message)
        self.assertIn("Hidden portfolios: 1", message)
        self.assertIn("Last trader checked: Alpha", message)
        self.assertIn("Paper net PnL: 3.2500 USDT", message)
        self.assertIn("No real orders are placed.", message)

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

    def test_kopyon_does_not_retry_rate_limit_response(self):
        session = RetrySession([RetryResponse(429), RetryResponse(200)])
        client = KopyonClient("test-key", session=session)

        with patch(
            "Src.Engines.AutonomousTechnicalAnalyst.binance_copy_trader_monitor.time.sleep"
        ) as sleep:
            with self.assertRaises(requests.exceptions.HTTPError):
                client.get_ranked_traders("30D")

        self.assertEqual(session.calls, 1)
        sleep.assert_not_called()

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

    def test_selection_audit_preserves_both_periods_and_rejection_reason(self):
        selected, diagnostics = select_top_traders(
            [
                {"traderId": "A", "name": "Alpha", "sharpeRatio": 2.0, "maxDrawdown": 0.10,
                 "copierPnl": 10, "pnl": 25, "winRate": 0.70},
                {"traderId": "B", "name": "Beta", "sharpeRatio": 1.5, "maxDrawdown": 0.10,
                 "copierPnl": -2, "pnl": 20, "winRate": 0.70},
            ],
            [
                {"traderId": "A", "name": "Alpha", "sharpeRatio": 1.8, "maxDrawdown": 0.12,
                 "copierPnl": 8, "pnl": 22, "winRate": 0.68},
                {"traderId": "B", "name": "Beta", "sharpeRatio": 1.4, "maxDrawdown": 0.11,
                 "copierPnl": -1, "pnl": 18, "winRate": 0.65},
            ],
            return_diagnostics=True,
        )
        self.assertEqual([item["trader_id"] for item in selected], ["A"])
        audit = {item["trader_id"]: item for item in diagnostics["candidate_audit"]}
        self.assertEqual(audit["A"]["decision"], "SELECTED")
        self.assertEqual(audit["A"]["ranking_30d"]["rank"], 1)
        self.assertEqual(audit["A"]["ranking_90d"]["rank"], 1)
        self.assertEqual(audit["B"]["decision"], "REJECTED")
        self.assertEqual(audit["B"]["rejection_reason"], "nonpositive_copier_pnl")

    def test_trade_window_stats_marks_missing_net_pnl_unavailable(self):
        from Src.Engines.AutonomousTechnicalAnalyst.binance_copy_trader_monitor import _trade_window_stats
        cutoff = 1000
        stats = _trade_window_stats([
            {"status": "CLOSED", "closedAt": 2000, "pnlCurrency": "USDT", "grossPnl": 5},
            {"status": "CLOSED", "closedAt": 3000, "pnlCurrency": "USDT", "grossPnl": -2, "netPnl": -2.2},
        ], cutoff)["USDT"]
        self.assertEqual(stats["gross_pnl"], 3)
        self.assertEqual(stats["net_pnl"], -2.2)
        self.assertEqual(stats["net_trade_count"], 1)
        self.assertEqual(stats["net_coverage_ratio"], 0.5)

    def test_manual_audit_forces_leaderboard_refresh(self):
        now = datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc)
        cached_state = {
            "selection": [{"trader_id": "A"}],
            "selection_updated_at": "2026-12-08T00:00:00+00:00",
            "selection_policy_version": 3,
        }
        self.assertFalse(selection_refresh_due(cached_state, now))
        self.assertTrue(selection_refresh_due(cached_state, now, force=True))

    def test_leaderboard_refreshes_after_one_hour(self):
        now = datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc)
        cached_state = {
            "selection": [{"trader_id": "A"}],
            "selection_updated_at": "2026-12-08T00:00:00+00:00",
            "selection_policy_version": 3,
        }
        self.assertTrue(selection_refresh_due(cached_state, now))

    def test_empty_selection_still_uses_hourly_leaderboard_cache(self):
        cached_state = {
            "selection": [],
            "selection_updated_at": "2026-12-08T00:00:00+00:00",
            "selection_policy_version": 3,
        }
        within_hour = datetime(2026, 12, 8, 0, 40, tzinfo=timezone.utc)
        after_hour = datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc)
        self.assertFalse(selection_refresh_due(cached_state, within_hour))
        self.assertTrue(selection_refresh_due(cached_state, after_hour))

    def test_candidate_research_queue_only_tracks_history_incomplete_candidates(self):
        observed_at = "2026-12-09T09:00:00+00:00"
        existing = [{
            "trader_id": "A",
            "status": "PENDING",
            "history_cursor": "cursor-2",
            "last_attempt_date": "2026-12-08",
            "history_pages_fetched": 1,
        }]
        audit = [
            {"trader_id": "A", "name": "Alpha", "weighted_rank": 1,
             "rejection_reason": "insufficient_closed_usdt_history"},
            {"trader_id": "B", "name": "Beta", "weighted_rank": 2,
             "rejection_reason": "low_win_rate"},
            {"trader_id": "C", "name": "Gamma", "weighted_rank": 3,
             "rejection_reason": "insufficient_closed_usdt_history"},
        ]
        queue = refresh_candidate_research_queue(existing, audit, observed_at)
        self.assertEqual([item["trader_id"] for item in queue], ["A", "C"])
        self.assertEqual(queue[0]["history_cursor"], "cursor-2")
        self.assertEqual(queue[0]["last_attempt_date"], "2026-12-08")
        self.assertEqual(queue[1]["status"], "PENDING")

    def test_candidate_research_target_rotates_and_obeys_daily_attempt_guard(self):
        queue = [
            {"trader_id": "A", "status": "PENDING", "last_attempt_date": None},
            {"trader_id": "B", "status": "PENDING", "last_attempt_date": None},
            {"trader_id": "C", "status": "PENDING", "last_attempt_date": None},
        ]
        today = "2026-12-09"
        first = select_candidate_research_target(queue, today)
        self.assertEqual(first["trader_id"], "A")
        first["last_attempt_date"] = today
        second = select_candidate_research_target(queue, today, "A")
        self.assertEqual(second["trader_id"], "B")
        self.assertEqual(
            select_candidate_research_target(queue, today, "B")["trader_id"],
            "C",
        )
        self.assertIsNone(select_candidate_research_target(
            [{"trader_id": "A", "status": "PENDING", "last_attempt_date": today}],
            today,
        ))

    def test_candidate_history_research_merges_pages_and_reaches_required_sample(self):
        observed = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)
        closed_at = int(observed.timestamp() * 1000)
        database = {"version": 1, "traders": {}}
        first_page = {
            "positions": [{
                "positionId": f"P{index}",
                "status": "CLOSED",
                "pnlCurrency": "USDT",
                "leverage": 3,
                "closedAt": closed_at - index * 1000,
                "grossPnl": 2,
            } for index in range(10)],
            "total": 20,
            "nextCursor": "cursor-page-2",
        }
        first_quality = merge_candidate_research_history(
            database, "A", "Alpha", first_page, observed.isoformat()
        )
        self.assertEqual(first_quality["sample_size"], 10)
        self.assertEqual(database["traders"]["A"]["history_backfill_cursor"], "cursor-page-2")

        second_page = {
            "positions": [{
                "positionId": f"P{index}",
                "status": "CLOSED",
                "pnlCurrency": "USDT",
                "leverage": 3,
                "closedAt": closed_at - index * 1000,
                "grossPnl": 2,
            } for index in range(10, 20)],
            "total": 20,
            "nextCursor": None,
        }
        second_quality = merge_candidate_research_history(
            database, "A", "Alpha", second_page, observed.isoformat()
        )
        self.assertEqual(second_quality["sample_size"], 20)
        self.assertTrue(second_quality["qualified"])
        self.assertEqual(
            database["traders"]["A"]["trade_history_sample"]["unique_positions_stored"],
            20,
        )
        self.assertIsNone(database["traders"]["A"]["history_backfill_cursor"])

    def test_copy_trader_audit_report_joins_performance_and_history(self):
        report = build_copy_trader_audit_report(
            {"candidate_audit": [{
                "trader_id": "A", "name": "Alpha", "decision": "SELECTED",
                "ranking_30d": {"rank": 1}, "ranking_90d": {"rank": 2},
            }], "unique_candidates": 1},
            {"traders": {"A": {
                "snapshots": {"30D": [{"observed_at": "2026-12-01T00:00:00+00:00", "pnl": 10, "copier_pnl": -2}]},
                "trade_history_sample": {"coverage": "PARTIAL_INCREMENTAL_SAMPLE"},
            }}},
            [{"trader_id": "A", "rank": 1}],
            "2026-12-07T00:00:00+00:00",
            selection_updated_at="2026-12-07T00:00:00+00:00",
        )
        self.assertEqual(report["candidate_count"], 1)
        self.assertEqual(report["candidates"][0]["performance"]["30D"]["copier_pnl"], -2)
        self.assertEqual(report["candidates"][0]["trade_history_sample"]["coverage"], "PARTIAL_INCREMENTAL_SAMPLE")
        self.assertEqual(report["candidates"][0]["performance_freshness"]["age_days"], 6.0)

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
        self.assertEqual(diagnostics["rejected_drawdown_over_limit"], 1)
        self.assertEqual(diagnostics["rejected_nonpositive_copier_pnl"], 1)
        self.assertEqual(diagnostics["eligible_candidates"], 1)

    def test_trader_leverage_profile_requires_20_closed_positions_and_majority_over_20x(self):
        from Src.Engines.AutonomousTechnicalAnalyst.binance_copy_trader_monitor import trader_leverage_profile

        insufficient = trader_leverage_profile([
            {"status": "CLOSED", "leverage": 5, "closedAt": index}
            for index in range(19)
        ])
        self.assertFalse(insufficient["qualified"])
        self.assertEqual(insufficient["reason"], "insufficient_leverage_history")

        mostly_safe = [
            {"status": "CLOSED", "leverage": 21 if index < 6 else 20, "closedAt": index}
            for index in range(20)
        ]
        safe_profile = trader_leverage_profile(mostly_safe)
        self.assertTrue(safe_profile["qualified"])
        self.assertEqual(safe_profile["high_leverage_ratio"], 0.30)

        mostly_high = [
            {"status": "CLOSED", "leverage": 21 if index < 7 else 20, "closedAt": index}
            for index in range(20)
        ]
        high_profile = trader_leverage_profile(mostly_high)
        self.assertFalse(high_profile["qualified"])
        self.assertEqual(high_profile["reason"], "high_leverage_ratio_above_limit")

    def test_selection_rejects_traders_without_qualified_leverage_history(self):
        safe = [
            {"status": "CLOSED", "leverage": 5, "closedAt": index,
             "pnlCurrency": "USDT", "grossPnl": 2 if index < 16 else -1}
            for index in range(20)
        ]
        high = [
            {"status": "CLOSED", "leverage": 21, "closedAt": index,
             "pnlCurrency": "USDT", "grossPnl": 2 if index < 16 else -1}
            for index in range(20)
        ]
        selected, diagnostics = select_top_traders(
            [{"traderId": "SAFE", "sharpeRatio": 2, "maxDrawdown": 0.1}],
            [{"traderId": "HIGH", "sharpeRatio": 2, "maxDrawdown": 0.1}],
            return_diagnostics=True,
            history_trades_by_trader={
                "SAFE": {str(i): item for i, item in enumerate(safe)},
                "HIGH": {str(i): item for i, item in enumerate(high)},
            },
        )
        self.assertEqual([item["trader_id"] for item in selected], ["SAFE"])
        self.assertEqual(diagnostics["rejected_high_leverage_ratio"], 1)




    def test_copy_quality_requires_same_day_history_and_qualified_sample(self):
        from Src.Engines.AutonomousTechnicalAnalyst.binance_copy_trader_monitor import copy_quality_is_current_and_verified

        now = datetime.now(timezone.utc)
        trader = {"copy_quality": {"qualified": True}}
        good = [
            {"status": "CLOSED", "pnlCurrency": "USDT", "leverage": 3,
             "closedAt": index, "grossPnl": 2 if index < 16 else -1}
            for index in range(20)
        ]
        self.assertTrue(
            copy_quality_is_current_and_verified(trader, good, now.isoformat(), now)
        )
        yesterday = (now - timedelta(days=1)).isoformat()
        self.assertFalse(
            copy_quality_is_current_and_verified(trader, good, yesterday, now)
        )
        weak = [
            {"status": "CLOSED", "pnlCurrency": "USDT", "leverage": 3,
             "closedAt": index, "grossPnl": -1}
            for index in range(20)
        ]
        self.assertFalse(
            copy_quality_is_current_and_verified(trader, weak, now.isoformat(), now)
        )
        self.assertFalse(
            copy_quality_is_current_and_verified({}, good, now.isoformat(), now)
        )

    def test_selection_rejects_known_hidden_portfolios_after_trade_quality(self):
        rankings = [
            {"traderId": "A", "name": "Hidden", "sharpeRatio": 5,
             "maxDrawdown": 0.05, "winRate": 0.9, "copierPnl": 100},
            {"traderId": "B", "name": "Visible", "sharpeRatio": 4,
             "maxDrawdown": 0.05, "winRate": 0.9, "copierPnl": 90},
        ]
        history = {
            trader_id: {
                str(index): {
                    "status": "CLOSED", "pnlCurrency": "USDT",
                    "leverage": 3, "closedAt": index,
                    "grossPnl": 2 if index < 16 else -1,
                }
                for index in range(20)
            }
            for trader_id in ("A", "B")
        }
        selected, diagnostics = select_top_traders(
            rankings, rankings, limit=10, return_diagnostics=True,
            history_trades_by_trader=history,
            profile_by_trader={
                "A": {"profile_status": "ok", "positions_shared": False,
                      "portfolio_status": "ACTIVE"},
                "B": {"profile_status": "ok", "positions_shared": True,
                      "portfolio_status": "ACTIVE"},
            },
        )
        self.assertEqual([item["trader_id"] for item in selected], ["B"])
        self.assertEqual(diagnostics["rejected_noncopyable_portfolio"], 1)

    def test_copy_quality_requires_profitable_consistent_recent_history(self):
        from Src.Engines.AutonomousTechnicalAnalyst.binance_copy_trader_monitor import trader_copy_quality_profile

        strong = [
            {"status": "CLOSED", "pnlCurrency": "USDT", "leverage": 5,
             "closedAt": index, "grossPnl": 3 if index < 16 else -1}
            for index in range(20)
        ]
        weak = [
            {"status": "CLOSED", "pnlCurrency": "USDT", "leverage": 5,
             "closedAt": index, "grossPnl": 1 if index < 12 else -2}
            for index in range(20)
        ]
        strong_profile = trader_copy_quality_profile(strong)
        weak_profile = trader_copy_quality_profile(weak)

        self.assertTrue(strong_profile["qualified"])
        self.assertEqual(strong_profile["sample_size"], 20)
        self.assertEqual(strong_profile["pnl_basis"], "gross_before_fees")
        self.assertFalse(weak_profile["qualified"])
        self.assertEqual(weak_profile["reason"], "nonpositive_recent_pnl")

    def test_copy_quality_prefers_net_pnl_when_complete(self):
        from Src.Engines.AutonomousTechnicalAnalyst.binance_copy_trader_monitor import trader_copy_quality_profile

        trades = [
            {"status": "CLOSED", "pnlCurrency": "USDT", "leverage": 3,
             "closedAt": index, "grossPnl": 5, "netPnl": 1}
            for index in range(20)
        ]
        profile = trader_copy_quality_profile(trades)
        self.assertTrue(profile["qualified"])
        self.assertEqual(profile["pnl_basis"], "net")
        self.assertEqual(profile["pnl"], 20.0)

    def test_kopyon_profile_and_history_endpoints_use_documented_parameters(self):
        session = FakeSession()
        client = KopyonClient("test-key", session=session)

        client.get_trader_profile("TRADER-1")
        self.assertTrue(session.request["url"].endswith("/traderProfile"))
        self.assertEqual(session.request["params"], {"traderId": "TRADER-1"})

        client.get_position_history("TRADER-1", rows=20, sort_by="closed", cursor="next-token")
        self.assertTrue(session.request["url"].endswith("/positionHistory"))
        self.assertEqual(
            session.request["params"],
            {"traderId": "TRADER-1", "rows": 20, "sortBy": "closed", "cursor": "next-token"},
        )

    def test_kopyon_performance_endpoint_uses_period_and_trader(self):
        session = FakeSession({"data": {"period": "90D", "pnl": 12.5}})
        client = KopyonClient("test-key", session=session)

        result = client.get_performance("TRADER-1", "90D")

        self.assertEqual(result["period"], "90D")
        self.assertTrue(session.request["url"].endswith("/performance"))
        self.assertEqual(
            session.request["params"],
            {"traderId": "TRADER-1", "period": "90D"},
        )

    def test_kopyon_performance_rejects_mismatched_period(self):
        client = KopyonClient(
            "test-key",
            session=FakeSession({"data": {"period": "30D", "pnl": 12.5}}),
        )
        with self.assertRaisesRegex(ValueError, "period mismatch"):
            client.get_performance("TRADER-1", "90D")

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

    def test_history_backfill_rotation_is_bounded_and_fair(self):
        selected = [{"trader_id": f"T{i}"} for i in range(10)]
        day_one = select_history_backfill_traders(selected, "2026-12-05", max_traders=5)
        day_two = select_history_backfill_traders(selected, "2026-12-06", max_traders=5)
        self.assertEqual(len(day_one), 5)
        self.assertEqual(len(day_two), 5)
        self.assertTrue(day_one.isdisjoint(day_two))
        self.assertEqual(day_one | day_two, {f"T{i}" for i in range(10)})

    def test_history_summary_preserves_hidden_flag(self):
        report = summarize_history({"positions": [], "hidden": True})
        self.assertTrue(report["history_hidden"])
        self.assertEqual(report["history_rows_fetched"], 0)

    def test_high_leverage_tiny_margin_position_is_excluded(self):
        position = {
            "symbol": "BTCUSDT",
            "side": "LONG",
            "size": 0.001,
            "entryPrice": 70000,
            "leverage": 100,
            "margin": 0.70,
            "pnlCurrency": "USDT",
            "sourceDetails": {"notional": 70, "marketType": "UM"},
        }
        reason = position_quality_rejection(position)
        self.assertEqual(reason["reason"], "leverage_above_copy_limit")
        self.assertEqual(reason["leverage"], 100)

    def test_high_leverage_with_material_margin_is_not_excluded(self):
        position = {
            "symbol": "BTCUSDT",
            "side": "LONG",
            "leverage": 100,
            "margin": 25,
            "pnlCurrency": "USDT",
            "sourceDetails": {"notional": 2500},
        }
        self.assertEqual(position_quality_rejection(position)["reason"], "leverage_above_copy_limit")

    def test_low_leverage_small_position_is_not_excluded(self):
        position = {
            "symbol": "BTCUSDT",
            "side": "LONG",
            "leverage": 10,
            "margin": 1,
            "pnlCurrency": "USDT",
            "openedAt": int(datetime.now(timezone.utc).timestamp() * 1000),
            "sourceDetails": {"notional": 20},
        }
        self.assertIsNone(position_quality_rejection(position))

    def test_twenty_x_position_is_allowed_but_above_twenty_x_is_rejected(self):
        opened_at = int(datetime.now(timezone.utc).timestamp() * 1000)
        allowed = {
            "symbol": "BTCUSDT", "side": "LONG", "leverage": 20,
            "pnlCurrency": "USDT", "openedAt": opened_at,
        }
        rejected = {
            "symbol": "ETHUSDT", "side": "SHORT", "leverage": 20.1,
            "pnlCurrency": "USDT", "openedAt": opened_at,
        }
        self.assertIsNone(position_quality_rejection(allowed))
        self.assertEqual(
            position_quality_rejection(rejected)["reason"],
            "leverage_above_copy_limit",
        )


    def test_position_quality_rejects_stale_or_missing_open_time(self):
        now = datetime.now(timezone.utc)
        stale = {
            "symbol": "BTCUSDT", "side": "LONG", "leverage": 5,
            "pnlCurrency": "USDT",
            "openedAt": int((now - timedelta(minutes=16)).timestamp() * 1000),
        }
        missing = {
            "symbol": "ETHUSDT", "side": "SHORT", "leverage": 3,
            "pnlCurrency": "USDT",
        }
        self.assertEqual(
            position_quality_rejection(stale, observed_at=now)["reason"],
            "source_position_too_old",
        )
        self.assertEqual(
            position_quality_rejection(missing, observed_at=now)["reason"],
            "missing_or_invalid_source_open_time",
        )

    def test_historical_median_margin_requires_five_valid_samples(self):
        trades = [
            {
                "leverage": 10, "pnlCurrency": "USDT",
                "maxOpenInterest": 0.01 * (index + 1),
                "entryPrice": 1000,
            }
            for index in range(4)
        ]
        self.assertIsNone(historical_median_margin(trades))
        trades.append({
            "leverage": 10, "pnlCurrency": "USDT",
            "maxOpenInterest": 0.05, "entryPrice": 1000,
        })
        self.assertEqual(historical_median_margin(trades), 3.0)

    def test_high_leverage_position_below_trader_median_is_excluded(self):
        position = {
            "symbol": "BTCUSDT", "side": "LONG", "leverage": 100,
            "margin": 20, "pnlCurrency": "USDT",
            "sourceDetails": {"notional": 2000},
        }
        reason = position_quality_rejection(position, reference_median_margin=300)
        self.assertEqual(reason["reason"], "leverage_above_copy_limit")

    def test_quality_filter_keeps_rejected_positions_in_audit_list(self):
        rejected = {
            "symbol": "BTCUSDT", "side": "LONG", "leverage": 100,
            "margin": 2, "pnlCurrency": "USDT",
        }
        accepted = {
            "symbol": "ETHUSDT", "side": "SHORT", "leverage": 10,
            "margin": 5, "pnlCurrency": "USDT",
            "openedAt": int(datetime.now(timezone.utc).timestamp() * 1000),
        }
        eligible, excluded = filter_position_quality([rejected, accepted])
        self.assertEqual(eligible, [accepted])
        self.assertEqual(len(excluded), 1)
        self.assertEqual(excluded[0]["position"], rejected)
        self.assertEqual(excluded[0]["filter"]["reason"], "leverage_above_copy_limit")

    def test_run_monitor_does_not_alert_or_track_filtered_position(self):
        class PositionClient(FakeClient):
            def get_open_positions(self, trader_id):
                self.calls.append(("positions", trader_id))
                return {
                    "hidden": False,
                    "positions": [
                        {
                            "positionId": "tiny-100x", "symbol": "BTCUSDT",
                            "side": "LONG", "size": 0.001, "entryPrice": 70000,
                            "leverage": 100, "margin": 0.70, "pnlCurrency": "USDT",
                            "sourceDetails": {"notional": 70, "marketType": "UM"},
                        },
                        {
                            "positionId": "valid-20x", "symbol": "ETHUSDT",
                            "side": "SHORT", "size": 1, "entryPrice": 3000,
                            "leverage": 20, "margin": 150, "pnlCurrency": "USDT",
                            "openedAt": int(datetime.now(timezone.utc).timestamp() * 1000),
                        },
                    ],
                }

        client = PositionClient()
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            initial_state = {
                "version": 2,
                "initialized": True,
                "diagnostics_date": datetime.now(timezone.utc).date().isoformat(),
                "selection": [{
                    "rank": 1, "trader_id": "A", "name": "Alpha",
                    "sharpe_ratio": 2.5, "max_drawdown": 0.1,
                }],
                "selection_updated_at": datetime.now(timezone.utc).isoformat(),
                "poll_index": 0,
                "traders": {"A": {"positions": {}, "hidden": False, "diagnostics": {}}},
                "telegram_outbox": [],
            }
            save_state(initial_state, state_path)
            state, messages = run_monitor(
                client=client, state_path=state_path, notify=False
            )

        self.assertEqual(len(messages), 1)
        self.assertIn("ETHUSDT", messages[0])
        self.assertNotIn("BTCUSDT", messages[0])
        self.assertEqual(set(state["traders"]["A"]["positions"]), {"tiny-100x", "valid-20x"})
        self.assertEqual(len(state["traders"]["A"]["excluded_positions"]), 1)
        self.assertEqual(
            state["traders"]["A"]["excluded_positions"][0]["filter"]["reason"],
            "leverage_above_copy_limit",
        )

    def test_paper_trade_uses_detection_mark_and_fixed_margin(self):
        now = datetime.now(timezone.utc)
        paper_state = initialize_paper_trading(now - timedelta(days=1))
        position = {
            "positionId": "paper-1",
            "symbol": "BTCUSDT",
            "side": "LONG",
            "size": 0.01,
            "entryPrice": 60000,
            "markPrice": 61000,
            "openedAt": int((now - timedelta(minutes=5)).timestamp() * 1000),
            "leverage": 5,
            "pnlCurrency": "USDT",
        }
        trade, reason = create_paper_trade(
            {"trader_id": "A", "name": "Alpha", "rank": 1},
            position, now, paper_state,
        )
        self.assertIsNone(reason)
        self.assertEqual(trade["initial_margin_usdt"], 100)
        self.assertEqual(trade["initial_notional_usdt"], 500)
        self.assertEqual(trade["detection_mark_price"], 61000)
        self.assertGreater(trade["entry_price"], 61000)
        self.assertGreater(trade["detection_delay_seconds"], 0)

    def test_paper_trade_rejects_leverage_above_10x(self):
        now = datetime.now(timezone.utc)
        paper_state = initialize_paper_trading(now - timedelta(days=1))
        position = {
            "positionId": "too-high-leverage", "symbol": "BTCUSDT", "side": "LONG",
            "markPrice": 60000, "openedAt": int((now - timedelta(minutes=1)).timestamp() * 1000),
            "leverage": 21, "pnlCurrency": "USDT",
        }
        trade, reason = create_paper_trade(
            {"trader_id": "A", "name": "Alpha", "rank": 1}, position, now, paper_state
        )
        self.assertIsNone(trade)
        self.assertEqual(reason, "leverage_above_copy_limit")

    def test_paper_trade_rejects_stale_source_position(self):
        now = datetime.now(timezone.utc)
        paper_state = initialize_paper_trading(now)
        position = {
            "positionId": "old-1", "symbol": "BTCUSDT", "side": "LONG",
            "entryPrice": 50000, "markPrice": 61000,
            "openedAt": int((now - timedelta(days=2)).timestamp() * 1000),
            "leverage": 5, "pnlCurrency": "USDT",
        }
        trade, reason = create_paper_trade(
            {"trader_id": "A", "name": "Alpha", "rank": 1},
            position, now, paper_state,
        )
        self.assertIsNone(trade)
        self.assertEqual(reason, "source_position_too_old")

    def test_paper_trade_rejects_missing_source_open_time(self):
        now = datetime.now(timezone.utc)
        paper_state = initialize_paper_trading(now)
        position = {
            "positionId": "no-open-time", "symbol": "ETHUSDT", "side": "SHORT",
            "entryPrice": 3000, "markPrice": 2800,
            "leverage": 3, "pnlCurrency": "USDT",
        }
        trade, reason = create_paper_trade(
            {"trader_id": "A", "name": "Alpha", "rank": 1},
            position, now, paper_state,
        )
        self.assertIsNone(trade)
        self.assertEqual(reason, "missing_or_invalid_source_open_time")

    def test_paper_partial_close_and_final_close_calculate_net_pnl(self):
        now = datetime.now(timezone.utc)
        paper_state = initialize_paper_trading(now - timedelta(days=1))
        position = {
            "positionId": "paper-2", "symbol": "BTCUSDT", "side": "LONG",
            "size": 2, "entryPrice": 100, "markPrice": 100,
            "openedAt": int((now - timedelta(minutes=5)).timestamp() * 1000),
            "leverage": 2, "pnlCurrency": "USDT",
        }
        trade, reason = create_paper_trade(
            {"trader_id": "A", "name": "Alpha", "rank": 1},
            position, now, paper_state,
        )
        self.assertIsNone(reason)
        reduced = dict(position, size=1, markPrice=110)
        self.assertTrue(apply_paper_partial_close(trade, position, reduced, now))
        self.assertAlmostEqual(trade["remaining_quantity"], trade["initial_quantity"] / 2)
        closed_history = {
            "positionId": "paper-2", "status": "CLOSED",
            "closedAt": int((now + timedelta(minutes=1)).timestamp() * 1000),
            "closePrice": 120,
        }
        self.assertTrue(close_paper_trade(trade, closed_history, 120, now + timedelta(minutes=1)))
        self.assertEqual(trade["status"], "CLOSED")
        self.assertGreater(trade["net_pnl_usdt"], 0)
        self.assertAlmostEqual(trade["roi"], trade["net_pnl_usdt"] / 100)

    def test_paper_summary_counts_closed_open_and_drawdown(self):
        now = datetime.now(timezone.utc)
        paper_state = initialize_paper_trading(now)
        paper_state["trades"] = {
            "closed": {
                "trader_id": "A", "trader_name": "Alpha", "status": "CLOSED",
                "net_pnl_usdt": -10, "fees_paid_usdt": 1,
            },
            "open": {
                "trader_id": "B", "trader_name": "Beta", "status": "OPEN",
                "unrealized_net_pnl_usdt": 5, "remaining_margin_usdt": 100,
                "fees_paid_usdt": 1,
            },
        }
        summary = paper_trading_summary(paper_state)
        self.assertEqual(summary["closed_trades"], 1)
        self.assertEqual(summary["open_trades"], 1)
        self.assertEqual(summary["total_net_pnl_usdt"], -5)
        self.assertAlmostEqual(summary["max_drawdown_pct"], 0.05)
        self.assertAlmostEqual(summary["total_roi_pct"], -0.05)

    def test_closed_history_matching_uses_position_id_and_requires_closed_status(self):
        trade = {
            "position_id": "abc",
            "symbol": "BTCUSDT",
            "side": "LONG",
            "opened_at_source": datetime.now(timezone.utc).isoformat(),
        }
        self.assertIsNone(find_closed_history_position({
            "positions": [{"positionId": "abc", "status": "OPEN", "closedAt": None}]
        }, trade))
        match = {"positionId": "abc", "status": "CLOSED", "closedAt": 1796200000000}
        self.assertEqual(
            find_closed_history_position({"positions": [match]}, trade), match
        )

    def test_run_monitor_opens_and_closes_paper_trade_using_detection_prices(self):
        class PaperClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.open_positions = True
                self.history_calls = 0

            def get_trader_profile(self, trader_id):
                self.calls.append(("profile", trader_id))
                return {
                    "name": "Alpha",
                    "sourceDetails": {
                        "status": "ACTIVE", "marketType": "UM",
                        "type": "PUBLIC", "positionsShared": True,
                        "currency": "USDT",
                    },
                }

            def get_open_positions(self, trader_id):
                self.calls.append(("positions", trader_id))
                if self.open_positions:
                    return {
                        "hidden": False,
                        "positions": [{
                            "positionId": "paper-live-1",
                            "symbol": "BTCUSDT",
                            "side": "LONG",
                            "size": 0.01,
                            "entryPrice": 60000,
                            "markPrice": 61000,
                            "openedAt": int((datetime.now(timezone.utc) - timedelta(minutes=2)).timestamp() * 1000),
                            "leverage": 5,
                            "margin": 100,
                            "pnlCurrency": "USDT",
                        }],
                    }
                return {"hidden": False, "positions": []}

            def get_position_history(self, trader_id, rows=20, sort_by="closed", cursor=None):
                self.calls.append(("history", trader_id, rows, sort_by, cursor))
                self.history_calls += 1
                if self.history_calls == 1:
                    positions = [
                        {
                            "positionId": f"quality-{index}",
                            "symbol": "BTCUSDT", "side": "LONG",
                            "status": "CLOSED", "pnlCurrency": "USDT",
                            "leverage": 5, "grossPnl": 2 if index < 16 else -1,
                            "closedAt": int((datetime.now(timezone.utc) - timedelta(minutes=index + 1)).timestamp() * 1000),
                        }
                        for index in range(20)
                    ]
                    return {"positions": positions, "total": 20}
                return {
                    "positions": [{
                        "positionId": "paper-live-1",
                        "symbol": "BTCUSDT",
                        "side": "LONG",
                        "status": "CLOSED",
                        "openedAt": int((datetime.now(timezone.utc) - timedelta(hours=1)).timestamp() * 1000),
                        "closedAt": int(datetime.now(timezone.utc).timestamp() * 1000),
                        "closePrice": 62000,
                    }],
                    "total": 1,
                }

        client = PaperClient()
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            now = datetime.now(timezone.utc)
            initial_state = {
                "version": 2,
                "initialized": True,
                "diagnostics_date": now.date().isoformat(),
                "selection": [{
                    "rank": 1, "trader_id": "A", "name": "Alpha",
                    "sharpe_ratio": 2.5, "max_drawdown": 0.1,
                    "copy_quality": {"qualified": True},
                }],
                "selection_updated_at": now.isoformat(),
                "selection_policy_version": 3,
                "poll_index": 0,
                "traders": {"A": {"positions": {}, "hidden": False, "diagnostics": {}}},
                "telegram_outbox": [],
                "paper_trading": initialize_paper_trading(now - timedelta(days=1)),
            }
            save_state(initial_state, state_path)
            with patch(
                "Src.Engines.AutonomousTechnicalAnalyst.binance_copy_trader_monitor.fetch_binance_mark_price",
                return_value=62000,
            ):
                opened_state, open_messages = run_monitor(
                    client=client, state_path=state_path, notify=False
                )
                self.assertEqual(len(open_messages), 1)
                self.assertEqual(opened_state["paper_trading"]["trades"]["A:paper-live-1"]["status"], "OPEN")
                client.open_positions = False
                closed_state, close_messages = run_monitor(
                    client=client, state_path=state_path, notify=False
                )

        trade = closed_state["paper_trading"]["trades"]["A:paper-live-1"]
        self.assertEqual(trade["status"], "CLOSED")
        self.assertGreater(trade["net_pnl_usdt"], 0)
        self.assertTrue(any("PAPER TRADE CLOSED" in item for item in close_messages))
        self.assertEqual(closed_state["paper_trading"]["close_history_calls"], 1)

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

    def test_untracked_eligible_open_position_is_detected_once(self):
        position = {
            "positionId": "existing-1", "symbol": "BTCUSDT", "side": "LONG",
            "leverage": 5, "markPrice": 61000, "pnlCurrency": "USDT",
        }
        current = {"existing-1": position}
        events = add_untracked_detected_positions([], current, {}, "A")
        self.assertEqual([event[0] for event in events], ["DETECTED"])
        self.assertEqual(events[0][1]["positionId"], "existing-1")

        tracked = {"A:existing-1": {"status": "OPEN"}}
        self.assertEqual(
            add_untracked_detected_positions([], current, tracked, "A"), []
        )

    def test_untracked_high_leverage_position_is_not_detected_for_paper(self):
        position = {
            "positionId": "high-1", "symbol": "BTCUSDT", "side": "LONG",
            "leverage": 21, "markPrice": 61000, "pnlCurrency": "USDT",
        }
        events = add_untracked_detected_positions(
            [], {"high-1": position}, {}, "A"
        )
        self.assertEqual(events, [])

    def test_history_refresh_does_not_send_per_trade_telegram_alerts(self):
        client = FakeClient()
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            state_path.write_text(json.dumps({
                "version": 1,
                "initialized": True,
                "diagnostics_date": None,
                "traders": {
                    "A": {
                        "positions": {},
                        "hidden": True,
                        "diagnostics": {
                            "history": {
                                "history_hidden": False,
                                "history_position_ids": ["older-position"],
                            }
                        },
                    },
                    "B": {
                        "positions": {},
                        "hidden": True,
                        "diagnostics": {
                            "history": {
                                "history_hidden": False,
                                "history_position_ids": ["older-position"],
                            }
                        },
                    },
                },
            }), encoding="utf-8")
            _, messages = run_monitor(
                client=client, state_path=state_path, notify=False
            )

        self.assertEqual(messages, [])

    def test_daily_history_refresh_rotates_through_every_selected_trader(self):
        client = FakeClient()
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            analytics_path = Path(directory) / "analytics.json"
            now = datetime.now(timezone.utc)
            today = now.date().isoformat()
            yesterday = (now - timedelta(days=1)).date().isoformat()
            analytics_path.write_text(json.dumps({
                "version": 1,
                "traders": {
                    "A": {"name": "Alpha", "history_last_fetched_at": f"{today}T01:00:00+00:00", "history_trades": {}},
                    "B": {"name": "Beta", "history_last_fetched_at": f"{yesterday}T23:00:00+00:00", "history_trades": {}},
                },
            }), encoding="utf-8")
            save_state({
                "version": 2,
                "initialized": True,
                "selection": [
                    {"rank": 1, "trader_id": "A", "name": "Alpha"},
                    {"rank": 2, "trader_id": "B", "name": "Beta"},
                ],
                "selection_updated_at": now.isoformat(),
                "selection_policy_version": 3,
                "poll_index": 0,
                "traders": {
                    "A": {"positions": {}, "hidden": True, "diagnostics": {}},
                    "B": {"positions": {}, "hidden": True, "diagnostics": {}},
                },
                "telegram_outbox": [],
            }, state_path)

            first_state, _ = run_monitor(
                client=client, state_path=state_path,
                analytics_path=analytics_path, notify=False,
            )
            self.assertNotIn(("profile", "A"), client.calls)
            self.assertFalse(any(call[0] == "history" and call[1] == "A" for call in client.calls))
            self.assertEqual(first_state["poll_index"], 1)

            second_state, _ = run_monitor(
                client=client, state_path=state_path,
                analytics_path=analytics_path, notify=False,
            )
            self.assertIn(("profile", "B"), client.calls)
            self.assertTrue(any(call[0] == "history" and call[1] == "B" for call in client.calls))
            self.assertEqual(second_state["diagnostics_date"], today)

            with analytics_path.open("r", encoding="utf-8") as handle:
                updated_analytics = json.load(handle)
            self.assertTrue(
                updated_analytics["traders"]["B"]["history_last_fetched_at"].startswith(today)
            )

    def test_history_backfill_fetches_one_cursor_page_and_persists_next_cursor(self):
        class PagedClient(FakeClient):
            def get_position_history(self, trader_id, rows=20, sort_by="closed", cursor=None):
                self.calls.append(("history", trader_id, rows, sort_by, cursor))
                if cursor is None:
                    return {
                        "positions": [{"positionId": f"{trader_id}-P1", "status": "CLOSED",
                                       "closedAt": 1796200000000, "grossPnl": 5,
                                       "pnlCurrency": "USDT"}],
                        "total": 40,
                        "nextCursor": "cursor-page-2",
                    }
                self.assert_cursor = cursor
                return {
                    "positions": [{"positionId": f"{trader_id}-P2", "status": "CLOSED",
                                   "closedAt": 1796200000000, "grossPnl": 3,
                                   "pnlCurrency": "USDT"}],
                    "total": 40,
                    "nextCursor": "cursor-page-3",
                }

        client = PagedClient()
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            analytics_path = Path(directory) / "analytics.json"
            run_monitor(
                client=client, state_path=state_path,
                analytics_path=analytics_path, notify=False,
            )
            with analytics_path.open("r", encoding="utf-8") as handle:
                database = json.load(handle)

        history_calls = [call for call in client.calls if call[0] == "history"]
        self.assertEqual(len(history_calls), 2)
        self.assertEqual(sum(call[4] is not None for call in history_calls), 1)
        for trader_id in ("A",):
            entry = database["traders"][trader_id]
            self.assertEqual(len(entry["history_trades"]), 2)
            self.assertEqual(entry["history_backfill_cursor"], "cursor-page-3")
            self.assertEqual(entry["history_backfill_pages_total"], 2)

    def test_failed_history_backfill_preserves_existing_cursor(self):
        database = {
            "version": 1,
            "traders": {
                "A": {
                    "trader_id": "A",
                    "name": "Alpha",
                    "history_backfill_cursor": "cursor-page-4",
                    "history_backfill_pages_total": 7,
                    "snapshots": {},
                }
            },
        }
        selected = [{"trader_id": "A", "name": "Alpha"}]
        history_results = {
            "A": {
                "positions": [],
                "total": 100,
                "nextCursor": "cursor-page-2",
                "backfill_attempted": True,
                "backfill_error": {"status": "error"},
                "backfill_pages_fetched": 1,
            }
        }

        updated = update_analytics_database(
            database, selected, {}, "2026-12-05T10:00:00+00:00",
            history_results=history_results,
        )

        entry = updated["traders"]["A"]
        self.assertEqual(entry["history_backfill_cursor"], "cursor-page-4")
        self.assertEqual(entry["history_backfill_pages_total"], 8)

    def test_telegram_outbox_retries_failed_alert_and_persists_acknowledgement(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            state = {"version": 2, "telegram_outbox": []}
            message = "Binance Futures | NEW POSITION\\nTrader: Alpha"

            _queue_telegram_alerts(state, [message], "2026-12-05T10:00:00+00:00")
            _queue_telegram_alerts(state, [message], "2026-12-05T10:01:00+00:00")
            self.assertEqual(len(state["telegram_outbox"]), 1)
            save_state(state, state_path)

            def failing_sender(_message):
                raise requests.exceptions.Timeout("telegram timeout")

            success, delivered = _deliver_telegram_outbox(
                state, state_path, send_func=failing_sender
            )
            self.assertFalse(success)
            self.assertEqual(delivered, 0)
            self.assertEqual(len(state["telegram_outbox"]), 1)
            self.assertEqual(state["telegram_outbox"][0]["attempts"], 1)

            sent = []
            success, delivered = _deliver_telegram_outbox(
                state, state_path, send_func=sent.append
            )
            self.assertTrue(success)
            self.assertEqual(delivered, 1)
            self.assertEqual(sent, [message])
            self.assertEqual(state["telegram_outbox"], [])

            persisted = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["telegram_outbox"], [])

    def test_telegram_outbox_keeps_only_unsent_messages_after_partial_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            first = "Trader Alpha opened BTCUSDT LONG"
            second = "Trader Beta opened ETHUSDT SHORT"
            state = {"version": 2, "telegram_outbox": []}
            _queue_telegram_alerts(
                state, [first, second], "2026-12-05T10:00:00+00:00"
            )
            save_state(state, state_path)

            sent = []

            def fail_on_second(message):
                if message == second:
                    raise requests.exceptions.Timeout("telegram timeout")
                sent.append(message)

            success, delivered = _deliver_telegram_outbox(
                state, state_path, send_func=fail_on_second
            )

            self.assertFalse(success)
            self.assertEqual(delivered, 1)
            self.assertEqual(sent, [first])
            self.assertEqual(
                [item["message"] for item in state["telegram_outbox"]],
                [second],
            )

            persisted = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(
                [item["message"] for item in persisted["telegram_outbox"]],
                [second],
            )

            retry_sent = []
            success, delivered = _deliver_telegram_outbox(
                state, state_path, send_func=retry_sent.append
            )
            self.assertTrue(success)
            self.assertEqual(delivered, 1)
            self.assertEqual(retry_sent, [second])
            self.assertEqual(state["telegram_outbox"], [])

    def test_profile_and_history_refresh_each_selected_trader_once_per_utc_day(self):
        client = FakeClient()
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            run_monitor(client=client, state_path=state_path, notify=False)
            run_monitor(client=client, state_path=state_path, notify=False)

        profile_calls = [call for call in client.calls if call[0] == "profile"]
        history_calls = [call for call in client.calls if call[0] == "history"]
        self.assertEqual(len(profile_calls), 2)
        self.assertEqual({call[1] for call in profile_calls}, {"A", "B"})
        self.assertEqual(len(history_calls), 2)
        self.assertEqual({call[1] for call in history_calls}, {"A", "B"})
        self.assertEqual(len([call for call in client.calls if call[0] == "positions"]), 2)

    def test_performance_summary_and_analytics_database(self):
        summary = summarize_performance({
            "period": "30D", "roi": 0.12, "pnl": 120, "copierPnl": 80,
            "maxDrawdown": 0.08, "winRate": 0.65, "wins": 13,
            "trades": 20, "sharpeRatio": 2.1,
        })
        self.assertEqual(summary["losses"], 7)
        self.assertEqual(summary["copier_pnl"], 80)

        selected = [{"trader_id": "A", "name": "Alpha"}]
        results = {"A": {
            "7D": {"period": "7D", "pnl": 10, "wins": 7, "trades": 10},
            "30D": {"period": "30D", "pnl": 20, "wins": 15, "trades": 20},
            "90D": {"period": "90D", "pnl": -5, "wins": 30, "trades": 50},
        }}
        history = {"A": {"total": 4, "positions": [
            {"positionId": "W1", "status": "CLOSED", "closedAt": 1796200000000,
             "grossPnl": 100, "pnlCurrency": "USDT"},
            {"positionId": "L1", "status": "CLOSED", "closedAt": 1796200000000,
             "grossPnl": -50, "pnlCurrency": "USDT"},
            {"positionId": "W2", "status": "CLOSED", "closedAt": 1796200000000,
             "grossPnl": 50, "pnlCurrency": "USDT"},
            {"positionId": "OLD", "status": "CLOSED", "closedAt": 1780000000000,
             "grossPnl": 999, "pnlCurrency": "USDT"},
        ]}}
        database = update_analytics_database(
            {"version": 1, "traders": {}}, selected, results,
            "2026-12-03T10:00:00+00:00", history_results=history,
        )
        scorecard = database["traders"]["A"]["scorecard"]
        self.assertEqual(scorecard["positive_periods"], 2)
        self.assertEqual(scorecard["periods_available"], 3)
        self.assertAlmostEqual(scorecard["consistency_ratio"], 2 / 3)
        self.assertTrue(scorecard["data_complete"])
        self.assertEqual(len(database["traders"]["A"]["snapshots"]["30D"]), 1)
        trade_stats = database["traders"]["A"]["trade_history_sample"]["windows"]["7D"]["USDT"]
        self.assertEqual(trade_stats["closed_trades"], 3)
        self.assertEqual(trade_stats["wins"], 2)
        self.assertEqual(trade_stats["losses"], 1)
        self.assertEqual(trade_stats["average_win_gross"], 75)
        self.assertEqual(trade_stats["average_loss_gross"], -50)
        self.assertEqual(trade_stats["profit_factor_gross"], 3)
        self.assertEqual(
            database["traders"]["A"]["trade_history_sample"]["unique_positions_stored"], 3
        )
        self.assertNotIn("OLD", database["traders"]["A"]["history_trades"])

    def test_performance_refresh_is_due_every_three_days(self):
        self.assertTrue(performance_refresh_due({}, "2026-12-03"))
        self.assertFalse(
            performance_refresh_due({"performance_date": "2026-12-02"}, "2026-12-03")
        )
        self.assertFalse(
            performance_refresh_due({"performance_attempt_date": "2026-12-02"}, "2026-12-03")
        )
        self.assertTrue(
            performance_refresh_due({"performance_attempt_date": "2026-11-30"}, "2026-12-03")
        )
        self.assertTrue(
            performance_refresh_due({"performance_date": "2026-11-30"}, "2026-12-03")
        )

    def test_failed_performance_refresh_is_recorded_without_marking_success(self):
        class PartiallyFailingClient(FakeClient):
            def get_performance(self, trader_id, period):
                if trader_id == "A" and period == "30D":
                    self.calls.append(("performance", trader_id, period))
                    raise RuntimeError("temporary provider failure")
                return super().get_performance(trader_id, period)

        client = PartiallyFailingClient()
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            analytics_path = Path(directory) / "analytics.json"
            run_monitor(
                client=client,
                state_path=state_path,
                analytics_path=analytics_path,
                notify=False,
            )
            with analytics_path.open("r", encoding="utf-8") as handle:
                database = json.load(handle)

        self.assertEqual(
            len([call for call in client.calls if call[0] == "performance"]), 3
        )
        self.assertEqual(database["traders"]["A"]["performance_status"], "partial_or_no_data")
        self.assertEqual(database["traders"]["A"]["performance_last_attempt_date"], datetime.now(timezone.utc).date().isoformat())

    def test_first_run_baselines_without_false_open_alerts(self):
        client = FakeClient()
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            state, messages = run_monitor(client=client, state_path=state_path, notify=False)
            self.assertTrue(state["initialized"])
            self.assertEqual(messages, [])
            self.assertEqual(len([call for call in client.calls if call[0] == "positions"]), 1)
            self.assertEqual(len([call for call in client.calls if call[0] == "profile"]), 1)
            self.assertEqual(len([call for call in client.calls if call[0] == "history"]), 1)
            self.assertEqual(len([call for call in client.calls if call[0] == "performance"]), 3)
            self.assertTrue(state["traders"]["A"]["diagnostics"]["profile"]["positions_shared"] is False)
            self.assertEqual(
                state["traders"]["A"]["diagnostics"]["history"]["history_pnl_by_currency"]["USDT"]["grossPnl"],
                12.5,
            )


if __name__ == "__main__":
    unittest.main()
