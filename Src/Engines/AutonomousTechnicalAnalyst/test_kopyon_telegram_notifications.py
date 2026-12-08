import unittest
from unittest.mock import patch

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications import (
    build_notifications,
)


EMPTY_STATE = {
    "sent_event_keys": [],
    "sent_alert_keys": [],
    "sent_paper_keys": [],
}


class KopyonTelegramNotificationTests(unittest.TestCase):
    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value=EMPTY_STATE,
    )
    def test_new_trader_activity_generates_notification(self, _):
        activity = {
            "generated_at": "2026-12-08T10:00:00+00:00",
            "traders": [{
                "name": "Trader A",
                "trader_id": "123",
                "source": "okx-copy-trading",
                "events": [{
                    "event_key": "okx:123:id:1",
                    "new_since_tracking_started": True,
                    "updated_at": None,
                    "trader_name": "Trader A",
                    "trader_id": "123",
                    "source": "okx-copy-trading",
                    "symbol": "BTCUSDT",
                    "side": "LONG",
                    "status": "OPEN",
                    "entry_price": 90000,
                }],
            }]
        }
        notifications, _, event_keys, _, _ = build_notifications(activity, {"traders": []})
        self.assertEqual(len(notifications), 1)
        self.assertIn("معامله جدید", notifications[0][1])
        self.assertEqual(event_keys, ["okx:123:id:1"])

    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value=EMPTY_STATE,
    )
    def test_only_activity_updated_in_current_poll_is_notified(self, _):
        activity = {
            "generated_at": "2026-12-08T10:00:00+00:00",
            "traders": [{
                "events": [
                    {"event_key": "old", "updated_at": "2026-12-07T10:00:00+00:00"},
                    {"event_key": "current", "updated_at": "2026-12-08T10:00:00+00:00"},
                ]
            }],
        }
        notifications, _, event_keys, _, _ = build_notifications(activity, {"traders": []})
        self.assertEqual(len(notifications), 1)
        self.assertEqual(event_keys, ["current"])
        self.assertIn("به‌روزرسانی معامله", notifications[0][1])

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
                    "unrealized_pnl": -12,
                    "position_id": "pos-1",
                }],
            }]
        }
        notifications, _, _, alert_keys, _ = build_notifications({"traders": []}, watch)
        self.assertEqual(len(notifications), 1)
        self.assertIn("هشدار پوزیشن باز زیان‌ده", notifications[0][1])
        self.assertEqual(len(alert_keys), 1)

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
        notifications, _, _, _, paper_keys = build_notifications({"traders": []}, watch)
        self.assertEqual(len(notifications), 2)
        self.assertEqual(len(paper_keys), 2)


if __name__ == "__main__":
    unittest.main()
