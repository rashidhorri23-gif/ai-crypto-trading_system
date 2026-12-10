import unittest
from unittest.mock import patch

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications import (
    build_notifications,
    deliver_notifications,
)


EMPTY_STATE = {
    "sent_event_keys": [],
    "sent_alert_keys": [],
    "sent_signal_keys": [],
    "sent_paper_keys": [],
    "sent_adoption_keys": [],
}


class KopyonTelegramNotificationTests(unittest.TestCase):

    def test_each_confirmed_delivery_is_persisted_and_failures_do_not_stop_later_alerts(self):
        import json
        import tempfile
        from pathlib import Path

        notifications = [("event-1", "first"), ("event-2", "second"), ("event-3", "third")]
        calls = []

        def sender(_token, _chat_id, message):
            calls.append(message)
            if message == "second":
                raise ConnectionError("connection reset")

        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            state = {"sent_event_keys": []}
            delivered, failed = deliver_notifications(
                notifications, state, ["event-1", "event-2", "event-3"],
                [], [], [], [], "token", "chat",
                state_path=state_path, sender=sender,
            )
            persisted = json.loads(state_path.read_text(encoding="utf-8"))

        self.assertEqual(delivered, 2)
        self.assertEqual(len(failed), 1)
        self.assertEqual(calls, ["first", "second", "third"])
        self.assertEqual(persisted["sent_event_keys"], ["event-1", "event-3"])

    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value=EMPTY_STATE,
    )
    def test_trade_history_records_do_not_generate_telegram_notifications(self, _):
        activity = {
            "generated_at": "2026-12-08T10:00:00+00:00",
            "traders": [{
                "name": "Trader A",
                "trader_id": "123",
                "source": "bitget-copy-trading",
                "events": [
                    {
                        "event_key": "bitget:123:closed-1",
                        "new_since_tracking_started": True,
                        "status": "CLOSED",
                        "symbol": "BTCUSDT",
                        "side": "LONG",
                    },
                    {
                        "event_key": "bitget:123:open-history-2",
                        "updated_at": "2026-12-08T10:00:00+00:00",
                        "status": "OPEN",
                        "symbol": "ETHUSDT",
                        "side": "SHORT",
                    },
                ],
            }],
        }
        notifications, _, event_keys, _, _, _, _ = build_notifications(activity, {"traders": []})
        self.assertEqual(notifications, [])
        self.assertEqual(event_keys, [])

    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value=EMPTY_STATE,
    )
    def test_loss_position_generates_alert_from_actual_watcher_shape(self, _):
        watch = {
            "traders": [{
                "name": "Trader B",
                "trader_id": "456",
                "source": "binance-copy-trading",
                "alerts": [{
                    "symbol": "ETHUSDT",
                    "side": "SHORT",
                    "leverage": 3,
                    "roi_percent": -5.0,
                    "entry_price": 92000,
                    "mark_price": 94500,
                    "unrealized_pnl": -12,
                    "position_id": "pos-1",
                }],
            }]
        }
        notifications, _, _, alert_keys, _, _, _ = build_notifications({"traders": []}, watch)
        self.assertEqual(len(notifications), 1)
        self.assertIn("هشدار پوزیشن باز زیان‌ده", notifications[0][1])
        self.assertIn("نقطه ورود تریدر: 92000", notifications[0][1])
        self.assertIn("قیمت فعلی (Mark): 94500", notifications[0][1])
        self.assertEqual(len(alert_keys), 1)
        self.assertTrue(alert_keys[0].endswith(":prices-v2"))

    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value=EMPTY_STATE,
    )
    def test_paper_trade_counts_generate_notifications(self, _):
        watch = {
            "generated_at": "2026-12-08T10:00:00+00:00",
            "summary": {
                "paper_trades_opened_this_run": 1,
                "paper_trades_closed_this_run": 2,
            },
        }
        notifications, _, _, _, _, paper_keys, _ = build_notifications({"traders": []}, watch)
        self.assertEqual(len(notifications), 2)
        self.assertEqual(len(paper_keys), 2)

    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value=EMPTY_STATE,
    )
    def test_adopted_losing_position_generates_separate_paper_notification(self, _):
        watch = {
            "traders": [{
                "name": "Red Shark",
                "trader_id": "r-1",
                "source": "bybit-copy-trading",
                "positions": [{
                    "paper_adoption_candidate": True,
                    "paper_trade_action": "PAPER_LOSS_POSITION_ADOPTED",
                    "position_id": "loss-1",
                    "symbol": "EDENUSDT",
                    "side": "SHORT",
                    "leverage": 10,
                    "roi_percent": -27.8,
                    "paper_trade_entry_price": 0.08395,
                }],
            }]
        }
        notifications, _, _, _, _, _, adoption_keys = build_notifications({"traders": []}, watch)
        self.assertEqual(len(notifications), 1)
        self.assertIn("پوزیشن باز زیان‌ده پذیرفته شد", notifications[0][1])
        self.assertIn("قیمت ورود شبیه‌سازی: 0.08395", notifications[0][1])
        self.assertIn("زیان قبلی تریدر منتقل نشده است", notifications[0][1])
        self.assertEqual(len(adoption_keys), 1)

    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value=EMPTY_STATE,
    )
    def test_budget_exhaustion_diagnostic_does_not_claim_http_429(self, _):
        activity = {
            "generated_at": "2026-12-08T16:00:00+00:00",
            "summary": {"api_errors": 0},
            "traders": [],
        }
        watch = {
            "generated_at": "2026-12-08T16:00:00+00:00",
            "summary": {"api_errors": 1},
            "traders": [{
                "error": "KopyonAuditBudgetExceeded: Kopyon API request budget exhausted (10)."
            }],
        }
        notifications, _, _, _, _, _, _ = build_notifications(activity, watch)
        diagnostic = [item for item in notifications if item[0].startswith("api-scan-error:")]
        self.assertEqual(len(diagnostic), 1)
        self.assertIn("سقف داخلی درخواست‌های این اجرای Watcher تکمیل شده", diagnostic[0][1])
        self.assertNotIn("HTTP 429", diagnostic[0][1])
        self.assertIn("اسکن ناقص است", diagnostic[0][1])

        already_sent_state = {
            **EMPTY_STATE,
            "sent_diagnostic_keys": ["api-scan-error:2026-12-08T16:00:00+00:00:1:0"],
        }
        with patch(
            "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
            return_value=already_sent_state,
        ):
            repeated, *_ = build_notifications(activity, watch)
        self.assertFalse(any(key.startswith("api-scan-error:") for key, _ in repeated))

    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value=EMPTY_STATE,
    )
    def test_actual_http_429_is_reported_only_when_present_in_error_details(self, _):
        watch = {
            "generated_at": "2026-12-08T17:00:00+00:00",
            "summary": {"api_errors": 1},
            "traders": [{
                "error": "KopyonAPIError: Kopyon API returned HTTP 429 for bitget-copy-trading/openPositions."
            }],
        }
        notifications, *_ = build_notifications({"traders": []}, watch)
        diagnostic = [message for key, message in notifications if key.startswith("api-scan-error:")]
        self.assertEqual(len(diagnostic), 1)
        self.assertIn("پاسخ واقعی HTTP 429", diagnostic[0])

    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value=EMPTY_STATE,
    )
    def test_unknown_api_error_does_not_guess_http_429(self, _):
        watch = {
            "generated_at": "2026-12-08T18:00:00+00:00",
            "summary": {"api_errors": 1},
            "traders": [{"error": "ConnectionError: connection reset"}],
        }
        notifications, *_ = build_notifications({"traders": []}, watch)
        diagnostic = [message for key, message in notifications if key.startswith("api-scan-error:")]
        self.assertEqual(len(diagnostic), 1)
        self.assertIn("پاسخ HTTP 429 تأیید نشده است", diagnostic[0])
        self.assertNotIn("HTTP 429 (محدودیت درخواست سرویس)", diagnostic[0])

    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value=EMPTY_STATE,
    )
    def test_eligible_entry_candidate_generates_copy_trader_signal(self, _):
        watch = {
            "generated_at": "2026-12-08T10:00:00+00:00",
            "traders": [{
                "name": "Trader C",
                "trader_id": "789",
                "source": "okx-copy-trading",
                "positions": [{
                    "entry_candidate": True,
                    "position_id": "position-9",
                    "symbol": "BTCUSDT",
                    "side": "LONG",
                    "roi_percent": 4.0,
                    "leverage": 3,
                    "paper_trade_action": "PAPER_TRADE_OPENED",
                    "paper_trade_entry_price": 90000,
                }],
            }],
        }
        notifications, _, _, _, signal_keys, _, _ = build_notifications({"traders": []}, watch)
        self.assertEqual(len(notifications), 1)
        self.assertIn("سیگنال کپی‌تریدینگ واجد شرایط ورود", notifications[0][1])
        self.assertEqual(len(signal_keys), 1)


if __name__ == "__main__":
    unittest.main()
