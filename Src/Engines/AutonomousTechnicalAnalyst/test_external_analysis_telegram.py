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

    def test_telegram_delivery_reports_chat_metadata_without_exposing_chat_id(self):
        import json
        from unittest.mock import Mock, patch

        from .external_analysis_telegram import send_external_analysis_to_telegram

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image_path = root / "chart.png"
            image_path.write_bytes(b"image")
            report_path = root / "report.json"
            sources_path = root / "sources.json"
            report_path.write_text(json.dumps({
                "status": "success",
                "analysis": {
                    "decision": "WAIT",
                    "market_bias": "BEARISH",
                    "confidence": 70,
                    "reasoning": "No entry.",
                    "source_references": ["source-1"],
                    "analyst_comparison": [{
                        "source_id": "source-1",
                        "published_view": "BEARISH",
                    }],
                },
            }), encoding="utf-8")
            sources_path.write_text(json.dumps({
                "sources": [{
                    "id": "source-1",
                    "name": "Source One",
                    "kind": "quantitative_technical_analysis",
                    "status": "success",
                    "screenshot_path": str(image_path),
                }],
            }), encoding="utf-8")

            response = Mock()
            response.raise_for_status.return_value = None
            response.json.return_value = {
                "ok": True,
                "result": {
                    "message_id": 321,
                    "chat": {
                        "id": 12345,
                        "type": "private",
                        "username": "recipient",
                    },
                },
            }
            with patch.dict("os.environ", {
                "TELEGRAM_BOT_TOKEN": "test-token",
                "TELEGRAM_CHAT_ID": "12345",
            }):
                with patch("Src.Engines.AutonomousTechnicalAnalyst.external_analysis_telegram.requests.post", return_value=response):
                    result = send_external_analysis_to_telegram(
                        report_path,
                        sources_path,
                        "https://example.com/report",
                    )

        self.assertEqual(result["message_id"], 321)
        self.assertEqual(result["chat_type"], "private")
        self.assertEqual(result["chat_username"], "recipient")
        self.assertTrue(result["chat_matches_config"])
        self.assertNotIn("chat_id", result)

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
