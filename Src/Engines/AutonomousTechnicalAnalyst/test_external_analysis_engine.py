"""Tests for external BTC technical-analysis synthesis."""

import json
import unittest

from .external_analysis_engine import (
    build_analysis_prompt,
    render_markdown,
    validate_analysis,
)


def _analysis(decision="WAIT"):
    return {
        "decision": decision,
        "market_bias": "NEUTRAL",
        "confidence": 60,
        "reasoning": "تحلیل آزمایشی",
        "source_consensus": "توافق محدود",
        "analyst_comparison": [
            {
                "source_id": "investing_technical",
                "published_view": "NEUTRAL",
                "key_levels": [],
                "summary": "خنثی",
                "freshness": "UNKNOWN",
            },
            {
                "source_id": "tradingview_ideas",
                "published_view": "UNCLEAR",
                "key_levels": [],
                "summary": "تحلیل دوم",
                "freshness": "UNKNOWN",
            }
        ],
        "bullish_scenario": {
            "trigger": "عبور از مقاومت",
            "supporting_evidence": [],
            "target_zone": [None, None],
            "invalidation": None,
        },
        "bearish_scenario": {
            "trigger": "شکست حمایت",
            "supporting_evidence": [],
            "target_zone": [None, None],
            "invalidation": None,
        },
        "entry_price": None,
        "stop_loss": None,
        "take_profit_1": None,
        "take_profit_2": None,
        "take_profit_3": None,
        "risk_reward_ratio": None,
        "source_references": ["investing_technical", "tradingview_ideas"],
        "data_limitations": [],
    }


class ExternalAnalysisValidationTests(unittest.TestCase):
    def test_markdown_renders_when_analysis_is_none(self):
        report = {
            "captured_at_utc": "2026-12-08T06:00:00Z",
            "status": "insufficient_sources",
            "analysis": None,
            "error": "Fewer than two public sources were collected successfully.",
            "sources": [],
        }
        markdown = render_markdown(report)
        self.assertIn("Decision: UNAVAILABLE", markdown)
        self.assertIn("Analysis unavailable:", markdown)
        self.assertIn("insufficient_sources", markdown)

    def test_markdown_handles_missing_scenario_objects(self):
        report = {
            "captured_at_utc": "2026-12-08T06:00:00Z",
            "status": "success",
            "analysis": {
                "decision": "WAIT",
                "market_bias": "NEUTRAL",
                "bullish_scenario": None,
                "bearish_scenario": None,
                "analyst_comparison": [],
                "data_limitations": [],
            },
            "sources": [],
        }
        markdown = render_markdown(report)
        self.assertIn("Bullish trigger: UNAVAILABLE", markdown)
        self.assertIn("Bearish trigger: UNAVAILABLE", markdown)

    def test_analysis_prompt_limits_evidence_and_flags_stale_ideas(self):
        collection = {
            "sources": [{
                "id": "tradingview_ideas",
                "name": "TradingView",
                "kind": "community_chart_ideas",
                "url": "https://example.com",
                "page_title": "BTC",
                "published_at_utc": None,
                "captured_at_utc": "2026-12-08T06:00:00Z",
                "page_text": "P" * 2500,
                "ideas": [{
                    "title": f"Idea {index}",
                    "url": f"https://example.com/{index}",
                    "text": "T" * 900,
                    "detail_text": "D" * 1500,
                    "published_at_utc": None,
                } for index in range(4)],
                "status": "success",
            }]
        }
        prompt = build_analysis_prompt(collection)
        evidence_text = prompt.split("SOURCE EVIDENCE:\\n", 1)[1].split(
            "\\n\\nMANDATORY RULES:", 1
        )[0]
        evidence = json.loads(evidence_text)
        self.assertEqual(len(evidence[0]["public_ideas"]), 2)
        self.assertEqual(len(evidence[0]["page_text"]), 1800)
        self.assertEqual(len(evidence[0]["public_ideas"][0]["text"]), 600)
        self.assertEqual(len(evidence[0]["public_ideas"][0]["detail_text"]), 1000)
        self.assertIn("within the last 48 hours", prompt)
        self.assertIn("differs from the", prompt)

    def setUp(self):
        self.sources = {
            "tradingview_ideas",
            "investing_technical",
            "fxstreet_analysis",
        }

    def test_wait_without_trade_levels_is_valid(self):
        validate_analysis(_analysis("WAIT"), self.sources)

    def test_long_requires_ordered_levels(self):
        data = _analysis("LONG")
        data.update({
            "market_bias": "BULLISH",
            "entry_price": 100,
            "stop_loss": 95,
            "take_profit_1": 105,
            "take_profit_2": 110,
            "take_profit_3": 120,
            "risk_reward_ratio": 1,
        })
        validate_analysis(data, self.sources)

    def test_short_requires_ordered_levels(self):
        data = _analysis("SHORT")
        data.update({
            "market_bias": "BEARISH",
            "entry_price": 100,
            "stop_loss": 105,
            "take_profit_1": 95,
            "take_profit_2": 90,
            "take_profit_3": 80,
            "risk_reward_ratio": 1,
        })
        validate_analysis(data, self.sources)

    def test_wait_rejects_trade_levels(self):
        data = _analysis("WAIT")
        data["entry_price"] = 100
        with self.assertRaisesRegex(ValueError, "WAIT analysis"):
            validate_analysis(data, self.sources)

    def test_invalid_long_geometry_is_rejected(self):
        data = _analysis("LONG")
        data.update({
            "entry_price": 100,
            "stop_loss": 101,
            "take_profit_1": 105,
            "take_profit_2": 110,
            "take_profit_3": 120,
            "risk_reward_ratio": 1,
        })
        with self.assertRaisesRegex(ValueError, "geometry"):
            validate_analysis(data, self.sources)

    def test_unknown_source_reference_is_rejected(self):
        data = _analysis()
        data["source_references"] = ["invented_source", "tradingview_ideas"]
        with self.assertRaisesRegex(ValueError, "not collected"):
            validate_analysis(data, self.sources)

    def test_inconsistent_risk_reward_ratio_is_rejected(self):
        data = _analysis("LONG")
        data.update({
            "market_bias": "BULLISH",
            "entry_price": 100,
            "stop_loss": 95,
            "take_profit_1": 105,
            "take_profit_2": 110,
            "take_profit_3": 120,
            "risk_reward_ratio": 2,
        })
        with self.assertRaisesRegex(ValueError, "does not match"):
            validate_analysis(data, self.sources)

    def test_confidence_out_of_range_is_rejected(self):
        data = _analysis()
        data["confidence"] = 101
        with self.assertRaisesRegex(ValueError, "between 0 and 100"):
            validate_analysis(data, self.sources)


if __name__ == "__main__":
    unittest.main()
