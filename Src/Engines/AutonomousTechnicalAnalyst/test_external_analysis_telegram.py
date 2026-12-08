"""Tests for conclusion-aligned Telegram image selection."""

import tempfile
import unittest
from pathlib import Path

from .external_analysis_telegram import (
    build_telegram_caption,
    choose_representative_image,
)


class TelegramImageSelectionTests(unittest.TestCase):
    def test_wait_bearish_selects_cited_bearish_quantitative_image(self):
        with tempfile.TemporaryDirectory() as directory:
            neutral_image = Path(directory) / "neutral.png"
            bearish_image = Path(directory) / "bearish.png"
            community_image = Path(directory) / "community.png"
            for path in (neutral_image, bearish_image, community_image):
                path.write_bytes(b"image")

            report = {
                "status": "success",
                "analysis": {
                    "decision": "WAIT",
                    "market_bias": "BEARISH",
                    "source_references": [
                        "btctiming_daily_analysis",
                        "vexoda_bitcoin_analysis",
                        "tradingview_ideas",
                    ],
                    "analyst_comparison": [
                        {"source_id": "btctiming_daily_analysis", "published_view": "NEUTRAL"},
                        {"source_id": "vexoda_bitcoin_analysis", "published_view": "BEARISH"},
                        {"source_id": "tradingview_ideas", "published_view": "BEARISH"},
                    ],
                },
            }
            collection = {
                "sources": [
                    {
                        "id": "btctiming_daily_analysis",
                        "name": "BTCtiming",
                        "kind": "quantitative_technical_analysis",
                        "status": "success",
                        "screenshot_path": str(neutral_image),
                    },
                    {
                        "id": "vexoda_bitcoin_analysis",
                        "name": "Vexoda",
                        "kind": "quantitative_technical_analysis",
                        "status": "success",
                        "screenshot_path": str(bearish_image),
                    },
                    {
                        "id": "tradingview_ideas",
                        "name": "TradingView",
                        "kind": "community_chart_ideas",
                        "status": "success",
                        "screenshot_path": str(community_image),
                    },
                ],
            }

            selected_path, selected_name, selected_id = choose_representative_image(
                report, collection
            )
            self.assertEqual(selected_path, bearish_image)
            self.assertEqual(selected_name, "Vexoda")
            self.assertEqual(selected_id, "vexoda_bitcoin_analysis")

    def test_telegram_caption_marks_wait_as_no_trade(self):
        report = {
            "analysis": {
                "decision": "WAIT",
                "market_bias": "BEARISH",
                "confidence": 55,
                "reasoning": "هم‌جهتی نزولی هست، اما ستاپ کامل نیست.",
            }
        }
        caption = build_telegram_caption(report, "Vexoda", "https://example.com/report")
        self.assertIn("تصمیم نهایی: WAIT", caption)
        self.assertIn("معامله‌ای پیشنهاد نمی‌شود", caption)
        self.assertIn("تصویر پیوست: Vexoda", caption)

    def test_missing_cited_screenshot_blocks_delivery(self):
        report = {
            "status": "success",
            "analysis": {
                "decision": "WAIT",
                "market_bias": "BEARISH",
                "source_references": ["vexoda_bitcoin_analysis"],
                "analyst_comparison": [],
            },
        }
        with self.assertRaises(FileNotFoundError):
            choose_representative_image(report, {"sources": []})


if __name__ == "__main__":
    unittest.main()
