import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from Src.Engines.NewsIntelligence import engine
from Src.Engines.AutonomousTechnicalAnalyst import ai_providers


class NewsIntelligenceTests(unittest.TestCase):
    def test_rss_parser_extracts_article(self):
        xml = b"""<?xml version='1.0'?><rss><channel><item>
        <title>Bitcoin ETF update</title>
        <link>https://example.com/story</link>
        <description>Institutional flows update</description>
        <pubDate>Mon, 07 Dec 2026 10:00:00 GMT</pubDate>
        </item></channel></rss>"""
        with patch.object(engine.requests, "get") as get:
            get.return_value.content = xml
            get.return_value.raise_for_status.return_value = None
            rows = engine.fetch_rss_source({
                "name": "Example",
                "url": "https://example.com/rss",
                "type": "crypto_media",
            })
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "Bitcoin ETF update")
        self.assertEqual(rows[0]["url"], "https://example.com/story")

    def test_ai_report_rejects_unprovided_source_url(self):
        report = {
            "executive_summary": "Summary",
            "overall_news_bias": "MIXED",
            "alert_level": "MEDIUM",
            "future_news_forecasts": [{
                "forecast": "A possible development",
                "evaluation_question": "Will the regulator publish an official update?",
                "success_criteria": "An official regulator release confirms an update.",
                "evaluation_deadline_utc": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
                "time_window": "7D",
                "probability_pct": 55,
                "direction": "MIXED",
                "confidence": "LOW",
                "rationale": "Limited evidence",
                "supporting_source_urls": ["https://forged.example/story"],
                "invalidation_conditions": [],
            }],
        }
        with self.assertRaisesRegex(ValueError, "not supplied"):
            engine._validate_report(report, {"https://source.example/story"})

    def test_report_sanitizer_removes_out_of_window_forecasts_and_untrusted_urls(self):
        allowed_url = "https://source.example/story"
        report = {
            "executive_summary": "Summary",
            "overall_news_bias": "MIXED",
            "alert_level": "MEDIUM",
            "future_news_forecasts": [
                {
                    "forecast": "Valid forecast",
                    "evaluation_question": "Will an official update be published?",
                    "success_criteria": "An official release confirms the update.",
                    "evaluation_deadline_utc": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
                    "probability_pct": 55,
                    "supporting_source_urls": [allowed_url, "https://forged.example/story"],
                },
                {
                    "forecast": "Out of window forecast",
                    "evaluation_question": "Will an update be published?",
                    "success_criteria": "An official release appears.",
                    "evaluation_deadline_utc": (datetime.now(timezone.utc) + timedelta(days=10)).isoformat(),
                    "probability_pct": 50,
                    "supporting_source_urls": [allowed_url],
                },
            ],
            "key_facts": [
                {"fact": "Verified fact", "source_urls": [allowed_url, "https://forged.example/fact"]}
            ],
            "limitations": [],
        }

        sanitized = engine._sanitize_report_evidence(report, {allowed_url})
        validated = engine._validate_report(sanitized, {allowed_url})

        self.assertEqual(len(validated["future_news_forecasts"]), 1)
        self.assertEqual(
            validated["future_news_forecasts"][0]["supporting_source_urls"],
            [allowed_url],
        )
        self.assertEqual(validated["key_facts"][0]["source_urls"], [allowed_url])
        self.assertTrue(any("forecast(s) were omitted" in item for item in validated["limitations"]))
        self.assertTrue(any("unsupported source URL" in item for item in validated["limitations"]))

    def test_report_sanitizer_removes_forecasts_with_missing_or_naive_deadlines(self):
        report = {
            "executive_summary": "Summary",
            "overall_news_bias": "NEUTRAL",
            "alert_level": "LOW",
            "future_news_forecasts": [
                {
                    "forecast": "Missing deadline",
                    "evaluation_question": "Will it happen?",
                    "success_criteria": "An official source confirms it.",
                    "probability_pct": 50,
                },
                {
                    "forecast": "Naive deadline",
                    "evaluation_question": "Will it happen?",
                    "success_criteria": "An official source confirms it.",
                    "evaluation_deadline_utc": (datetime.now() + timedelta(days=2)).isoformat(),
                    "probability_pct": 50,
                },
            ],
        }
        sanitized = engine._sanitize_report_evidence(report, set())
        validated = engine._validate_report(sanitized, set())
        self.assertEqual(validated["future_news_forecasts"], [])
        self.assertTrue(any("forecast(s) were omitted" in item for item in validated["limitations"]))

    def test_ai_report_rejects_invalid_probability(self):
        report = {
            "executive_summary": "Summary",
            "overall_news_bias": "NEUTRAL",
            "alert_level": "LOW",
            "future_news_forecasts": [{
                "forecast": "Possible",
                "evaluation_question": "Will an official update be published?",
                "success_criteria": "A source confirms publication.",
                "evaluation_deadline_utc": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
                "probability_pct": 140,
                "supporting_source_urls": [],
            }],
        }
        with self.assertRaisesRegex(ValueError, "between 0 and 100"):
            engine._validate_report(report, set())

    def test_merge_state_deduplicates_and_preserves_forecast_history(self):
        article = {"id": "a1", "title": "Headline"}
        state = {"version": 1, "articles": [article], "forecasts": []}
        merged, added = engine.merge_state(state, [article, {"id": "a2"}], None)
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["id"], "a2")
        self.assertEqual({row["id"] for row in merged["articles"]}, {"a1", "a2"})

    def test_calendar_parser_ignores_script_and_style_content(self):
        parser = engine._PageTextParser()
        parser.feed("<html><style>hidden css</style><script>hidden js</script><body>FOMC meeting December 9</body></html>")
        self.assertIn("FOMC meeting December 9", " ".join(parser.parts))
        self.assertNotIn("hidden css", " ".join(parser.parts))
        self.assertNotIn("hidden js", " ".join(parser.parts))

    def test_bls_schedule_fallback_urls_include_month_boundary(self):
        now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
        urls = engine._bls_schedule_fallback_urls(now)
        self.assertEqual(
            urls,
            [
                "https://blsmon1.bls.gov/schedule/2026/12_sched_list.htm",
                "https://blsmon1.bls.gov/schedule/2027/01_sched_list.htm",
            ],
        )

    def test_bls_calendar_uses_official_monthly_fallback_after_ics_forbidden(self):
        primary_response = Mock()
        primary_response.raise_for_status.side_effect = engine.requests.HTTPError("403 Forbidden")
        fallback_responses = []
        for month_name in ("December 2026", "January 2027"):
            response = Mock()
            response.raise_for_status.return_value = None
            response.text = f"<html><body><h1>{month_name}</h1><p>Official release schedule</p></body></html>"
            fallback_responses.append(response)

        with patch.object(
            engine,
            "_bls_schedule_fallback_urls",
            return_value=[
                "https://blsmon1.bls.gov/schedule/2026/12_sched_list.htm",
                "https://blsmon1.bls.gov/schedule/2027/01_sched_list.htm",
            ],
        ):
            with patch.object(
                engine.requests,
                "get",
                side_effect=[primary_response] + fallback_responses,
            ) as get:
                pages, errors = engine.collect_event_calendars(sources=[{
                    "name": "US Bureau of Labor Statistics Release Schedule",
                    "url": "https://www.bls.gov/schedule/news_release/bls.ics",
                }])

        self.assertEqual(errors, [])
        self.assertEqual(len(pages), 2)
        self.assertEqual(
            [page["url"] for page in pages],
            [
                "https://blsmon1.bls.gov/schedule/2026/12_sched_list.htm",
                "https://blsmon1.bls.gov/schedule/2027/01_sched_list.htm",
            ],
        )
        self.assertIn("December 2026", pages[0]["content"])
        self.assertIn("January 2027", pages[1]["content"])
        self.assertEqual(get.call_count, 3)

    def test_forecast_scorecard_uses_brier_score(self):
        state = {
            "forecasts": [
                {"evaluation_status": "RESOLVED", "actual_outcome": 1, "brier_score": 0.04},
                {"evaluation_status": "RESOLVED", "actual_outcome": 0, "brier_score": 0.09},
                {"evaluation_status": "INCONCLUSIVE", "brier_score": None},
                {"evaluation_status": "PENDING"},
            ]
        }
        scorecard = engine.build_forecast_scorecard(state)
        self.assertEqual(scorecard["resolved_forecasts"], 2)
        self.assertEqual(scorecard["inconclusive_forecasts"], 1)
        self.assertEqual(scorecard["pending_forecasts"], 1)
        self.assertEqual(scorecard["brier_score"], 0.065)

    def test_forecast_deadline_must_be_within_seven_days(self):
        report = {
            "executive_summary": "Summary",
            "overall_news_bias": "NEUTRAL",
            "alert_level": "LOW",
            "future_news_forecasts": [{
                "forecast": "Possible",
                "evaluation_question": "Will a release be published?",
                "success_criteria": "An official release appears.",
                "evaluation_deadline_utc": (datetime.now(timezone.utc) + timedelta(days=10)).isoformat(),
                "probability_pct": 50,
                "supporting_source_urls": [],
            }],
        }
        with self.assertRaisesRegex(ValueError, "within the next seven days"):
            engine._validate_report(report, set())


    def test_forecast_evaluation_isolates_evidence_and_closes_uncovered_forecasts(self):
        now = datetime.now(timezone.utc)
        old_issue = now - timedelta(days=5)
        old_deadline = now - timedelta(days=4)
        new_issue = now - timedelta(days=3)
        new_deadline = now - timedelta(days=2)
        article_time = now - timedelta(days=2, hours=12)
        article_url = "https://example.com/new-evidence"
        state = {
            "articles": [{
                "id": "article-1",
                "url": article_url,
                "title": "New evidence",
                "collected_at": article_time.isoformat(),
                "published_at": article_time.isoformat(),
            }],
            "forecasts": [
                {
                    "id": "old-forecast",
                    "generated_at": old_issue.isoformat(),
                    "forecast": {
                        "evaluation_deadline_utc": old_deadline.isoformat(),
                        "probability_pct": 60,
                    },
                    "evaluation_status": "PENDING",
                },
                {
                    "id": "new-forecast",
                    "generated_at": new_issue.isoformat(),
                    "forecast": {
                        "evaluation_deadline_utc": new_deadline.isoformat(),
                        "probability_pct": 80,
                    },
                    "evaluation_status": "PENDING",
                },
            ],
        }
        model_response = {
            "status": "success",
            "response_text": json.dumps({
                "evaluations": [{
                    "forecast_id": "new-forecast",
                    "outcome": "YES",
                    "evidence_basis": "DIRECT_CONFIRMATION",
                    "rationale": "The supplied article confirms the criteria.",
                    "evidence_urls": [article_url],
                }]
            }),
        }
        with patch.object(engine, "ask_openrouter", return_value=model_response) as ask:
            updated, applied = engine.evaluate_due_forecasts(state)

        self.assertEqual(set(applied), {"old-forecast", "new-forecast"})
        self.assertEqual(updated["forecasts"][0]["evaluation_status"], "INCONCLUSIVE")
        self.assertEqual(updated["forecasts"][1]["evaluation_status"], "RESOLVED")
        self.assertAlmostEqual(updated["forecasts"][1]["brier_score"], 0.04)
        prompt = ask.call_args.args[0]
        self.assertIn('"new-forecast"', prompt)
        self.assertNotIn('"old-forecast"', prompt)

    def test_forecast_no_based_only_on_absence_is_inconclusive(self):
        now = datetime.now(timezone.utc)
        issue = now - timedelta(days=3)
        deadline = now - timedelta(days=1)
        article_url = "https://example.com/unrelated-coverage"
        state = {
            "articles": [{
                "id": "article-absence",
                "url": article_url,
                "title": "Unrelated market coverage",
                "summary": "The article does not mention the forecast event.",
                "published_at": (now - timedelta(days=2)).isoformat(),
                "collected_at": (now - timedelta(days=2)).isoformat(),
            }],
            "forecasts": [{
                "id": "absence-forecast",
                "generated_at": issue.isoformat(),
                "forecast": {
                    "evaluation_deadline_utc": deadline.isoformat(),
                    "probability_pct": 70,
                },
                "evaluation_status": "PENDING",
            }],
        }
        model_response = {
            "status": "success",
            "response_text": json.dumps({
                "evaluations": [{
                    "forecast_id": "absence-forecast",
                    "outcome": "NO",
                    "evidence_basis": "ABSENCE_ONLY",
                    "rationale": "No confirming report appeared in the supplied feed.",
                    "evidence_urls": [article_url],
                }]
            }),
        }
        with patch.object(engine, "ask_openrouter", return_value=model_response):
            updated, applied = engine.evaluate_due_forecasts(state)

        self.assertEqual(applied, ["absence-forecast"])
        forecast = updated["forecasts"][0]
        self.assertEqual(forecast["evaluation_status"], "INCONCLUSIVE")
        self.assertEqual(forecast["evaluation"]["outcome"], "UNCLEAR")
        self.assertEqual(forecast["evaluation"]["evidence_basis"], "ABSENCE_ONLY")
        self.assertIsNone(forecast["brier_score"])

    def test_forecast_no_with_direct_contradiction_is_resolved(self):
        now = datetime.now(timezone.utc)
        issue = now - timedelta(days=3)
        deadline = now - timedelta(days=1)
        article_url = "https://example.com/official-cancellation"
        state = {
            "articles": [{
                "id": "article-contradiction",
                "url": article_url,
                "title": "Official cancellation notice",
                "summary": "The regulator explicitly cancelled the scheduled release.",
                "published_at": (now - timedelta(days=2)).isoformat(),
                "collected_at": (now - timedelta(days=2)).isoformat(),
            }],
            "forecasts": [{
                "id": "contradicted-forecast",
                "generated_at": issue.isoformat(),
                "forecast": {
                    "evaluation_deadline_utc": deadline.isoformat(),
                    "probability_pct": 70,
                },
                "evaluation_status": "PENDING",
            }],
        }
        model_response = {
            "status": "success",
            "response_text": json.dumps({
                "evaluations": [{
                    "forecast_id": "contradicted-forecast",
                    "outcome": "NO",
                    "evidence_basis": "DIRECT_CONTRADICTION",
                    "rationale": "The official notice explicitly cancels the event.",
                    "evidence_urls": [article_url],
                }]
            }),
        }
        with patch.object(engine, "ask_openrouter", return_value=model_response):
            updated, applied = engine.evaluate_due_forecasts(state)

        self.assertEqual(applied, ["contradicted-forecast"])
        forecast = updated["forecasts"][0]
        self.assertEqual(forecast["evaluation_status"], "RESOLVED")
        self.assertEqual(forecast["evaluation"]["outcome"], "NO")
        self.assertEqual(forecast["evaluation"]["evidence_basis"], "DIRECT_CONTRADICTION")
        self.assertAlmostEqual(forecast["brier_score"], 0.49)

    def test_forecast_evidence_uses_publication_time_not_late_collection_time(self):
        issued_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
        deadline = datetime(2026, 12, 9, tzinfo=timezone.utc)
        late_collected_old_article = {
            "published_at": "Mon, 30 Nov 2026 10:00:00 GMT",
            "collected_at": "2026-12-03T10:00:00+00:00",
        }
        published_in_window = {
            "published_at": "Tue, 08 Dec 2026 09:00:00 GMT",
            "collected_at": "2026-12-09T10:00:00+00:00",
        }
        invalid_publication_date = {
            "published_at": "not-a-date",
            "collected_at": "2026-12-03T10:00:00+00:00",
        }

        self.assertFalse(
            engine._article_published_between(
                late_collected_old_article, issued_at, deadline
            )
        )
        self.assertTrue(
            engine._article_published_between(
                published_in_window, issued_at, deadline
            )
        )
        self.assertFalse(
            engine._article_published_between(
                invalid_publication_date, issued_at, deadline
            )
        )

    def test_forecast_evidence_falls_back_to_collection_time_when_publication_date_missing(self):
        issued_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
        deadline = datetime(2026, 12, 8, tzinfo=timezone.utc)
        article = {"collected_at": "2026-12-03T10:00:00+00:00"}

        self.assertTrue(
            engine._article_published_between(article, issued_at, deadline)
        )

    def test_telegram_failure_is_reported_without_raising(self):
        with patch.object(engine, "send_telegram_message", side_effect=RuntimeError("Telegram unavailable")):
            result = engine.deliver_telegram_report({"alert_level": "HIGH"}, 2, [])
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("Telegram unavailable", result["error"])
    def test_forecast_scorecard_groups_resolved_forecasts_by_topic_and_probability(self):
        state = {
            "forecasts": [
                {
                    "evaluation_status": "RESOLVED",
                    "actual_outcome": 1,
                    "brier_score": 0.04,
                    "forecast": {"topic": "ETF_FLOWS", "probability_pct": 80},
                },
                {
                    "evaluation_status": "RESOLVED",
                    "actual_outcome": 0,
                    "brier_score": 0.36,
                    "forecast": {"topic": "ETF_FLOWS", "probability_pct": 60},
                },
                {
                    "evaluation_status": "RESOLVED",
                    "actual_outcome": 1,
                    "brier_score": 0.01,
                    "forecast": {"probability_pct": 90},
                },
                {
                    "evaluation_status": "PENDING",
                    "forecast": {"topic": "MACRO", "probability_pct": 70},
                },
            ]
        }

        scorecard = engine.build_forecast_scorecard(state)

        self.assertEqual(scorecard["topic_performance"]["ETF_FLOWS"]["resolved_forecasts"], 2)
        self.assertEqual(scorecard["topic_performance"]["ETF_FLOWS"]["observed_yes_rate_pct"], 50.0)
        self.assertEqual(scorecard["topic_performance"]["UNCLASSIFIED"]["resolved_forecasts"], 1)
        self.assertEqual(scorecard["probability_calibration"]["80-89"]["resolved_forecasts"], 1)
        self.assertEqual(scorecard["probability_calibration"]["90-100"]["resolved_forecasts"], 1)
        self.assertEqual(scorecard["probability_calibration"]["70-79"]["resolved_forecasts"], 0)
        self.assertIsNone(scorecard["probability_calibration"]["70-79"]["brier_score"])

    def test_forecast_scorecard_excludes_pending_and_inconclusive_from_calibration(self):
        state = {
            "forecasts": [
                {"evaluation_status": "PENDING", "forecast": {"topic": "MACRO", "probability_pct": 75}},
                {"evaluation_status": "INCONCLUSIVE", "forecast": {"topic": "MACRO", "probability_pct": 65}},
            ]
        }

        scorecard = engine.build_forecast_scorecard(state)

        self.assertEqual(scorecard["topic_performance"], {})
        self.assertEqual(scorecard["resolved_forecasts"], 0)
        self.assertIsNone(scorecard["brier_score"])
        self.assertEqual(
            scorecard["calibration_note"],
            "Only resolved forecasts are included. Empty groups have null metrics. Historical forecasts without an explicit topic are UNCLASSIFIED.",
        )

    def test_state_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            expected = {"version": 1, "articles": [], "forecasts": []}
            engine.save_state(expected, path)
            self.assertEqual(engine.load_state(path)["version"], 1)


    def test_news_analysis_uses_configured_nonreasoning_free_model_by_default(self):
        article = {"url": "https://example.com/story", "title": "Example"}
        valid_report = {
            "executive_summary": "News summary",
            "overall_news_bias": "NEUTRAL",
            "alert_level": "LOW",
            "future_news_forecasts": [],
        }
        model_result = {
            "status": "success",
            "response_text": json.dumps(valid_report),
            "provider": "openrouter",
            "model": "openrouter/free",
        }
        with patch.dict("os.environ", {}, clear=True):
            with patch.object(engine, "ask_openrouter", return_value=model_result) as ask:
                engine.analyze_news([article])
        self.assertEqual(ask.call_args.kwargs["model_override"], "openrouter/free")
        self.assertEqual(ask.call_args.kwargs["reasoning_effort"], "none")
        self.assertEqual(ask.call_args.kwargs["max_tokens_override"], 12000)
        self.assertEqual(ask.call_args.kwargs["response_format"], {"type": "json_object"})

    def test_news_analysis_retries_with_distinct_nonreasoning_free_model(self):
        article = {"url": "https://example.com/story", "title": "Example"}
        model_result = {
            "status": "success",
            "response_text": json.dumps({
                "executive_summary": "News summary",
                "overall_news_bias": "NEUTRAL",
                "alert_level": "LOW",
                "future_news_forecasts": [],
            }),
            "provider": "openrouter",
            "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
        }
        failed_result = {
            "status": "error",
            "error": "openrouter/free: Response validation failed: no readable text",
        }
        with patch.dict("os.environ", {}, clear=True):
            with patch.object(
                engine,
                "ask_openrouter",
                side_effect=[failed_result, model_result],
            ) as ask:
                report = engine.analyze_news([article])

        self.assertEqual(report["overall_news_bias"], "NEUTRAL")
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(ask.call_args_list[1].kwargs["model_override"], "nvidia/nemotron-3-ultra-550b-a55b:free")
        self.assertEqual(ask.call_args_list[1].kwargs["max_tokens_override"], 16000)
        self.assertEqual(ask.call_args_list[1].kwargs["reasoning_effort"], "none")
        self.assertEqual(ask.call_args_list[1].kwargs["response_format"], {"type": "json_object"})


    def test_news_analysis_retries_when_primary_returns_invalid_json(self):
        article = {"url": "https://example.com/story", "title": "Example"}
        valid_report = {
            "executive_summary": "Fallback summary",
            "overall_news_bias": "NEUTRAL",
            "alert_level": "LOW",
            "future_news_forecasts": [],
        }
        primary_result = {
            "status": "success",
            "response_text": "This is not JSON",
            "provider": "openrouter",
            "model": "openrouter/free",
        }
        fallback_result = {
            "status": "success",
            "response_text": json.dumps(valid_report),
            "provider": "openrouter",
            "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
        }
        with patch.dict("os.environ", {}, clear=True):
            with patch.object(
                engine,
                "ask_openrouter",
                side_effect=[primary_result, fallback_result],
            ) as ask:
                report = engine.analyze_news([article])

        self.assertEqual(report["executive_summary"], "Fallback summary")
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(ask.call_args_list[1].kwargs["model_override"], "nvidia/nemotron-3-ultra-550b-a55b:free")



    def test_forecast_evaluation_uses_news_fallback_models_and_json_mode(self):
        now = datetime.now(timezone.utc)
        issue = now - timedelta(days=3)
        deadline = now - timedelta(days=1)
        article_url = "https://example.com/evaluation-evidence"
        state = {
            "articles": [{
                "id": "article-fallback",
                "url": article_url,
                "title": "Evidence",
                "published_at": (now - timedelta(days=2)).isoformat(),
                "collected_at": (now - timedelta(days=2)).isoformat(),
            }],
            "forecasts": [{
                "id": "fallback-forecast",
                "generated_at": issue.isoformat(),
                "forecast": {
                    "evaluation_deadline_utc": deadline.isoformat(),
                    "probability_pct": 65,
                },
                "evaluation_status": "PENDING",
            }],
        }
        failed = {"status": "error", "error": "Model unavailable"}
        success = {
            "status": "success",
            "response_text": json.dumps({"evaluations": [{
                "forecast_id": "fallback-forecast",
                "outcome": "YES",
                "evidence_basis": "DIRECT_CONFIRMATION",
                "rationale": "Direct evidence confirms the criteria.",
                "evidence_urls": [article_url],
            }]}),
        }
        with patch.dict("os.environ", {}, clear=True):
            with patch.object(engine, "ask_openrouter", side_effect=[failed, success]) as ask:
                updated, applied = engine.evaluate_due_forecasts(state)

        self.assertEqual(applied, ["fallback-forecast"])
        self.assertEqual(updated["forecasts"][0]["evaluation_status"], "RESOLVED")
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(
            ask.call_args_list[0].kwargs["model_override"],
            "nvidia/nemotron-3-ultra-550b-a55b:free",
        )
        self.assertEqual(
            ask.call_args_list[1].kwargs["model_override"],
            "nvidia/nemotron-3.5-lightning:free",
        )
        self.assertEqual(ask.call_args_list[0].kwargs["reasoning_effort"], "none")
        self.assertEqual(
            ask.call_args_list[0].kwargs["response_format"],
            {"type": "json_object"},
        )

    def test_forecast_evaluation_provider_failure_keeps_forecast_pending(self):
        now = datetime.now(timezone.utc)
        issue = now - timedelta(days=3)
        deadline = now - timedelta(days=1)
        article_url = "https://example.com/evaluation-evidence"
        state = {
            "articles": [{
                "id": "article-retry",
                "url": article_url,
                "title": "Evidence",
                "published_at": (now - timedelta(days=2)).isoformat(),
                "collected_at": (now - timedelta(days=2)).isoformat(),
            }],
            "forecasts": [{
                "id": "retry-forecast",
                "generated_at": issue.isoformat(),
                "forecast": {
                    "evaluation_deadline_utc": deadline.isoformat(),
                    "probability_pct": 65,
                },
                "evaluation_status": "PENDING",
            }],
        }
        with patch.object(
            engine,
            "ask_openrouter",
            return_value={"status": "error", "error": "HTTP 404: model not found"},
        ):
            updated, applied = engine.evaluate_due_forecasts(state)

        self.assertEqual(applied, [])
        self.assertEqual(updated["forecasts"][0]["evaluation_status"], "PENDING")
        self.assertEqual(
            updated["forecasts"][0]["last_evaluation_attempt"]["status"],
            "RETRY_PENDING",
        )
        self.assertEqual(updated["forecast_scorecard"]["pending_forecasts"], 1)

    def test_news_notification_gate_sends_daily_digest_and_important_alerts(self):
        self.assertTrue(engine.should_send_telegram_report({"alert_level": "LOW"}, force_analysis=True))
        self.assertTrue(engine.should_send_telegram_report({"alert_level": "HIGH"}))
        self.assertTrue(engine.should_send_telegram_report({"alert_level": "CRITICAL"}))
        self.assertFalse(engine.should_send_telegram_report({"alert_level": "MEDIUM"}))

    def test_openrouter_provider_passes_json_response_format(self):
        provider_response = {
            "choices": [{
                "message": {"content": '{"ok": true}'},
                "finish_reason": "stop",
            }],
            "usage": {},
        }
        with patch.object(ai_providers.Config, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(
                ai_providers,
                "_request_with_retry",
                return_value={
                    "success": True,
                    "data": provider_response,
                    "attempts": 1,
                },
            ) as request:
                result = ai_providers.ask_openrouter(
                    "Return JSON",
                    model_override="nvidia/nemotron-3-ultra-550b-a55b:free",
                    reasoning_effort="none",
                    max_tokens_override=100,
                    response_format={"type": "json_object"},
                )

        self.assertEqual(result["status"], "success")
        self.assertEqual(request.call_args.args[2]["response_format"], {"type": "json_object"})



if __name__ == "__main__":
    unittest.main()
