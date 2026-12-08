"""Tests for external BTC technical-analysis synthesis."""

import json
import unittest

from .external_analysis_engine import (
    build_analysis_prompt,
    filter_unverified_source_levels,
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
                "source_id": "coinlore_btc_technical",
                "published_view": "NEUTRAL",
                "key_levels": [],
                "summary": "خنثی",
                "freshness": "UNKNOWN",
            },
            {
                "source_id": "investember_btc_technical",
                "published_view": "UNCLEAR",
                "key_levels": [],
                "summary": "تحلیل دوم",
                "freshness": "UNKNOWN",
            },
            {
                "source_id": "finora_btc_analysis",
                "published_view": "BEARISH",
                "key_levels": [],
                "summary": "تحلیل سوم",
                "freshness": "UNKNOWN",
            }
        ],
        "bullish_trigger": "عبور از مقاومت",
        "bearish_trigger": "شکست حمایت",
        "entry_price": None,
        "stop_loss": None,
        "take_profit_1": None,
        "take_profit_2": None,
        "take_profit_3": None,
        "risk_reward_ratio": None,
        "source_references": [
            "coinlore_btc_technical",
            "investember_btc_technical",
            "finora_btc_analysis",
        ],
        "data_limitations": [],
    }


class ExternalAnalysisValidationTests(unittest.TestCase):
    def test_markdown_renders_when_analysis_is_none(self):
        report = {
            "captured_at_utc": "2026-12-08T06:00:00Z",
            "status": "insufficient_sources",
            "analysis": None,
            "error": "Fewer than three independent technical-analysis sources were collected successfully.",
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
        evidence_text = prompt.split("EVIDENCE:\n", 1)[1].split(
            "\n\nRULES:", 1
        )[0]
        evidence = json.loads(evidence_text)
        self.assertEqual(evidence, [])
        self.assertIn("Ignore undated community ideas", prompt)
        self.assertIn("max 20 words", prompt)

    def test_unverified_source_levels_are_removed(self):
        collection = {
            "sources": [{
                "id": "delta_exchange_research",
                "status": "success",
                "page_text": (
                    "BTC resistance 48,000-50,000 USD; "
                    "critical support 40,000-41,000 USD."
                ),
            }]
        }
        analysis = {
            "decision": "WAIT",
            "source_references": ["delta_exchange_research"],
            "analyst_comparison": [{
                "source_id": "delta_exchange_research",
                "key_levels": [
                    "Support 45,000-41,000",
                    "Resistance 48,000-50,000",
                ],
            }],
            "bullish_trigger": "Break above 49,000",
            "bearish_trigger": "Break below 40,000",
            "data_limitations": [],
        }
        filter_unverified_source_levels(analysis, collection)
        self.assertEqual(
            analysis["analyst_comparison"][0]["key_levels"],
            ["Resistance 48,000-50,000"],
        )
        self.assertIsNone(analysis["bullish_trigger"])
        self.assertEqual(analysis["bearish_trigger"], "Break below 40,000")
        self.assertTrue(analysis["data_limitations"])

    def test_unverified_trade_levels_downgrade_to_wait(self):
        analysis = _analysis("SHORT")
        analysis.update({
            "market_bias": "BEARISH",
            "entry_price": 100,
            "stop_loss": 105,
            "take_profit_1": 95,
            "take_profit_2": 90,
            "take_profit_3": 80,
            "risk_reward_ratio": 1,
        })
        collection = {
            "sources": [
                {
                    "id": "investing_technical",
                    "status": "success",
                    "page_text": "BTC levels entry 100 stop 105 targets 95 and 90.",
                },
                {
                    "id": "tradingview_ideas",
                    "status": "success",
                    "page_text": "BTC market data without a third target.",
                },
            ]
        }
        filter_unverified_source_levels(analysis, collection)
        self.assertEqual(analysis["decision"], "WAIT")
        self.assertIsNone(analysis["entry_price"])
        self.assertIsNone(analysis["risk_reward_ratio"])

    def setUp(self):
        self.sources = {
            "coinlore_btc_technical",
            "investember_btc_technical",
            "finora_btc_analysis",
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
        data["source_references"] = [
            "invented_source",
            "investember_btc_technical",
            "finora_btc_analysis",
        ]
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
