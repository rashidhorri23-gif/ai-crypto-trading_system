import unittest
from unittest.mock import patch

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications import (
    build_notifications,
)


class KopyonTelegramNotificationTests(unittest.TestCase):
    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value={"sent_event_keys": [], "sent_alert_keys": [], "sent_paper_keys": []},
    )
    def test_new_trader_activity_generates_notification(self, _):
        activity = {
            "traders": [{
                "name": "Trader A",
                "trader_id": "123",
                "source": "okx-copy-trading",
                "events": [{
                    "event_key": "okx:123:position:1",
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
        notifications, _, event_keys, _ = build_notifications(activity, {"traders": []})
        self.assertEqual(len(notifications), 1)
        self.assertIn("معامله جدید", notifications[0][1])
        self.assertEqual(event_keys, ["okx:123:position:1"])

    @patch(
        "Src.Engines.AutonomousTechnicalAnalyst.kopyon_telegram_notifications._load",
        return_value={"sent_event_keys": [], "sent_alert_keys": [], "sent_paper_keys": []},
    )
    def test_loss_position_generates_alert(self, _):
        watch = {"traders": [{
            "name": "Trader B",
            "trader_id": "456",
            "source": "binance-copy-trading",
            "alerts": [{
                "symbol": "ETHUSDT",
                "side": "SHORT",
                "leverage": 3,
                "roi_percent": -5.0,
                "unrealized_pnl": -12,
            }],
        }]}
        notifications, _, _, alert_keys = build_notifications({"traders": []}, watch)
        self.assertEqual(len(notifications), 1)
        self.assertIn("هشدار پوزیشن باز زیان‌ده", notifications[0][1])
        self.assertEqual(len(alert_keys), 1)


if __name__ == "__main__":
    unittest.main()
