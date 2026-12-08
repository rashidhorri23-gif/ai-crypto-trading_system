import unittest
import tempfile
import json
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch

from Src.Engines.AutonomousTechnicalAnalyst import btc_scenario_monitor as monitor
from Src.Engines.AutonomousTechnicalAnalyst import btc_scenario_performance as performance
from Src.Engines.AutonomousTechnicalAnalyst import daily_btc_analysis as daily_analysis
from Src.Engines.AutonomousTechnicalAnalyst import telegram_report


def candles(interval, count, start=1_700_000_000, mode="up"):
    rows = []
    for index in range(count):
        if mode == "up":
            close = 100.0 + index * 0.2
        elif mode == "down":
            close = 200.0 - index * 0.2
        else:
            close = 100.0 + (index % 4) * 0.01
        rows.append({
            "timestamp": start + index * interval,
            "open": close - 0.02,
            "high": close + 0.1,
            "low": close - 0.1,
            "close": close,
            "volume": 10.0,
        })
    return rows


class TestContinuousAnalysis(unittest.TestCase):
    def test_analysis_checkpoint_uses_confirmed_15m_candle_id(self):
        with patch.object(
            daily_analysis,
            "load_state",
            return_value={"last_successful_15m_candle_id": "1700000000"},
        ):
            self.assertTrue(daily_analysis.already_analyzed(candle_id="1700000000"))
            self.assertFalse(daily_analysis.already_analyzed(candle_id="1700000900"))

    def test_analysis_history_is_append_only_and_links_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            history_path = Path(directory) / "btc_analysis_history.json"
            analysis = {
                "analysis_id": "analysis-two",
                "analysis_parent_id": "analysis-one",
                "generated_at": "2026-12-06T12:00:00+00:00",
                "decision": "WAIT",
                "market_bias": "NEUTRAL",
                "confidence": 55,
                "entry": {"entry_type": "NONE", "entry_price": None},
                "stop_loss": None,
                "take_profit_1": None,
                "take_profit_2": None,
                "take_profit_3": None,
                "forecast": {"timeframes": {}},
                "conditional_trade_plans": {"LONG": {"status": "UNAVAILABLE"}},
                "reasoning": "Prior scenarios remain under review.",
                "previous_signal_action": "NONE",
            }
            with patch.object(daily_analysis, "ANALYSIS_HISTORY_FILE", history_path):
                daily_analysis.append_analysis_history(analysis)
                daily_analysis.append_analysis_history(analysis)
            saved = json.loads(history_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["analyses"]), 1)
            self.assertEqual(saved["analyses"][0]["analysis_parent_id"], "analysis-one")
            self.assertIn("conditional_trade_plans", saved["analyses"][0])

    def test_live_1h_context_builds_confirmed_features(self):
        start = 1_700_000_000
        hourly = candles(3600, 240, start=start, mode="up")
        now = datetime.fromtimestamp(start + 240 * 3600 + 30, timezone.utc)
        result = daily_analysis.load_live_timeframe_data("1H", hourly, now)
        self.assertGreaterEqual(result["closed_candle_count"], 205)
        self.assertTrue(result["freshness"]["is_fresh"])
        self.assertIn("ema_200", result["data"].columns)
        self.assertIn("market_structure", result["data"].columns)

    def test_frozen_4h_breakout_levels_use_previous_20_confirmed_candles(self):
        import pandas as pd

        rows = []
        for index in range(21):
            rows.append({
                "timestamp": 1_700_000_000 + index * 14400,
                "high": 100.0 + index,
                "low": 80.0 - index,
                "open": 90.0,
                "close": 91.0,
                "volume": 10.0,
            })
        result = {"4H": {"data": pd.DataFrame(rows)}}
        levels = daily_analysis.calculate_4h_breakout_levels(result)
        self.assertEqual(levels["LONG"], 119.0)
        self.assertEqual(levels["SHORT"], 61.0)


    def test_compact_vision_context_preserves_frozen_breakout_levels(self):
        timeframes = {
            timeframe: {
                "source": "OKX",
                "freshness": {},
                "data_quality": {},
                "closed_candle_count": 220,
                "latest_close": 100.0,
                "latest_confirmed_candle": {"close": 100.0},
                "recent_confirmed_candles": [],
                "detected_chart_patterns": [],
            }
            for timeframe in ("4H", "1H", "15M", "5M")
        }
        market_context = {
            "symbol": "BTC-USDT",
            "source": "OKX",
            "analysis_time_utc": "2026-12-08T00:00:00+00:00",
            "scenario_activation": {
                "frozen_4h_breakout_levels": {
                    "LONG": 110.0,
                    "SHORT": 90.0,
                }
            },
            "timeframes": timeframes,
            "data_status": {},
            "data_quality": {},
        }

        compact = daily_analysis.compact_vision_context(
            market_context, None, None
        )

        self.assertEqual(
            compact["scenario_activation"]["frozen_4h_breakout_levels"],
            {"LONG": 110.0, "SHORT": 90.0},
        )

    def test_frozen_4h_forecast_geometry_accepts_coherent_scenarios(self):
        market_context = {
            "scenario_activation": {
                "frozen_4h_breakout_levels": {
                    "LONG": 110.0,
                    "SHORT": 90.0,
                }
            },
            "timeframes": {"4H": {"latest_close": 100.0}},
        }
        forecast = {
            "4H": {
                "bullish": {
                    "target_zone_low": 112.0,
                    "target_zone_high": 120.0,
                    "invalidation_price": 95.0,
                },
                "bearish": {
                    "target_zone_low": 80.0,
                    "target_zone_high": 88.0,
                    "invalidation_price": 115.0,
                },
            }
        }

        daily_analysis.validate_frozen_4h_forecast_geometry(
            forecast, market_context
        )

    def test_frozen_4h_forecast_rejects_bullish_target_below_breakout(self):
        market_context = {
            "scenario_activation": {
                "frozen_4h_breakout_levels": {
                    "LONG": 110.0,
                    "SHORT": 90.0,
                }
            },
            "timeframes": {"4H": {"latest_close": 100.0}},
        }
        forecast = {
            "4H": {
                "bullish": {
                    "target_zone_low": 105.0,
                    "target_zone_high": 109.0,
                    "invalidation_price": 95.0,
                },
                "bearish": {
                    "target_zone_low": 80.0,
                    "target_zone_high": 88.0,
                    "invalidation_price": 115.0,
                },
            }
        }

        with self.assertRaisesRegex(ValueError, "bullish target zone"):
            daily_analysis.validate_frozen_4h_forecast_geometry(
                forecast, market_context
            )

    def test_frozen_4h_forecast_rejects_bearish_target_above_breakout(self):
        market_context = {
            "scenario_activation": {
                "frozen_4h_breakout_levels": {
                    "LONG": 110.0,
                    "SHORT": 90.0,
                }
            },
            "timeframes": {"4H": {"latest_close": 100.0}},
        }
        forecast = {
            "4H": {
                "bullish": {
                    "target_zone_low": 112.0,
                    "target_zone_high": 120.0,
                    "invalidation_price": 95.0,
                },
                "bearish": {
                    "target_zone_low": 92.0,
                    "target_zone_high": 98.0,
                    "invalidation_price": 115.0,
                },
            }
        }

        with self.assertRaisesRegex(ValueError, "bearish target zone"):
            daily_analysis.validate_frozen_4h_forecast_geometry(
                forecast, market_context
            )

    def test_frozen_4h_forecast_requires_authoritative_levels(self):
        with self.assertRaisesRegex(ValueError, "levels are missing"):
            daily_analysis.validate_frozen_4h_forecast_geometry(
                {"4H": {}},
                {"timeframes": {"4H": {"latest_close": 100.0}}},
            )

    def test_compact_vision_context_preserves_frozen_breakout_levels(self):
        timeframes = {
            timeframe: {
                "source": "OKX",
                "freshness": {},
                "data_quality": {},
                "closed_candle_count": 220,
                "latest_close": 100.0,
                "latest_confirmed_candle": {"close": 100.0},
                "recent_confirmed_candles": [],
                "detected_chart_patterns": [],
            }
            for timeframe in ("4H", "1H", "15M", "5M")
        }
        market_context = {
            "symbol": "BTC-USDT",
            "source": "OKX",
            "analysis_time_utc": "2026-12-08T00:00:00+00:00",
            "scenario_activation": {
                "frozen_4h_breakout_levels": {
                    "LONG": 110.0,
                    "SHORT": 90.0,
                }
            },
            "timeframes": timeframes,
            "data_status": {},
            "data_quality": {},
        }

        compact = daily_analysis.compact_vision_context(
            market_context, None, None
        )

        self.assertEqual(
            compact["scenario_activation"]["frozen_4h_breakout_levels"],
            {"LONG": 110.0, "SHORT": 90.0},
        )

    def test_frozen_4h_forecast_geometry_accepts_coherent_scenarios(self):
        market_context = {
            "scenario_activation": {
                "frozen_4h_breakout_levels": {
                    "LONG": 110.0,
                    "SHORT": 90.0,
                }
            },
            "timeframes": {"4H": {"latest_close": 100.0}},
        }
        forecast = {
            "4H": {
                "bullish": {
                    "target_zone_low": 112.0,
                    "target_zone_high": 120.0,
                    "invalidation_price": 95.0,
                },
                "bearish": {
                    "target_zone_low": 80.0,
                    "target_zone_high": 88.0,
                    "invalidation_price": 115.0,
                },
            }
        }

        daily_analysis.validate_frozen_4h_forecast_geometry(
            forecast, market_context
        )

    def test_frozen_4h_forecast_rejects_bullish_target_below_breakout(self):
        market_context = {
            "scenario_activation": {
                "frozen_4h_breakout_levels": {
                    "LONG": 110.0,
                    "SHORT": 90.0,
                }
            },
            "timeframes": {"4H": {"latest_close": 100.0}},
        }
        forecast = {
            "4H": {
                "bullish": {
                    "target_zone_low": 105.0,
                    "target_zone_high": 109.0,
                    "invalidation_price": 95.0,
                },
                "bearish": {
                    "target_zone_low": 80.0,
                    "target_zone_high": 88.0,
                    "invalidation_price": 115.0,
                },
            }
        }

        with self.assertRaisesRegex(ValueError, "bullish target zone"):
            daily_analysis.validate_frozen_4h_forecast_geometry(
                forecast, market_context
            )

    def test_frozen_4h_forecast_rejects_bearish_target_above_breakout(self):
        market_context = {
            "scenario_activation": {
                "frozen_4h_breakout_levels": {
                    "LONG": 110.0,
                    "SHORT": 90.0,
                }
            },
            "timeframes": {"4H": {"latest_close": 100.0}},
        }
        forecast = {
            "4H": {
                "bullish": {
                    "target_zone_low": 112.0,
                    "target_zone_high": 120.0,
                    "invalidation_price": 95.0,
                },
                "bearish": {
                    "target_zone_low": 92.0,
                    "target_zone_high": 98.0,
                    "invalidation_price": 115.0,
                },
            }
        }

        with self.assertRaisesRegex(ValueError, "bearish target zone"):
            daily_analysis.validate_frozen_4h_forecast_geometry(
                forecast, market_context
            )

    def test_frozen_4h_forecast_requires_authoritative_levels(self):
        with self.assertRaisesRegex(ValueError, "levels are missing"):
            daily_analysis.validate_frozen_4h_forecast_geometry(
                {"4H": {}},
                {"timeframes": {"4H": {"latest_close": 100.0}}},
            )

    def test_wait_telegram_report_shows_conditional_entry_and_exit_levels(self):
        plan = {
            "status": "CONDITIONAL",
            "entry_zone_low": 99.0,
            "entry_zone_high": 101.0,
            "stop_loss": 95.0,
            "take_profit_1": 110.0,
            "take_profit_2": 115.0,
            "take_profit_3": 120.0,
            "risk_reward": {"tp1": 2.25, "tp2": 3.5, "tp3": 4.75},
        }
        analysis = {
            "decision": "WAIT",
            "market_bias": "NEUTRAL",
            "conditional_trade_plans": {"LONG": plan, "SHORT": plan},
            "reasoning": "شرایط ورود هنوز کامل نشده است.",
        }
        caption = telegram_report._build_caption(analysis, {"timeframes": {}})
        self.assertIn("سناریوی LONG شرطی", caption)
        self.assertIn("99.00 تا 101.00", caption)
        self.assertIn("حد ضرر: 95.00", caption)
        self.assertIn("110.00 | 115.00 | 120.00", caption)
        self.assertIn("2.25 / 3.5 / 4.75", caption)


class TestIndicators(unittest.TestCase):
    def test_ema_requires_full_period(self):
        self.assertIsNone(monitor.ema([1.0, 2.0], 3))
        self.assertAlmostEqual(monitor.ema([1.0, 2.0, 3.0], 3), 2.25)

    def test_rsi_rising_series_is_100(self):
        self.assertEqual(monitor.rsi([float(i) for i in range(20)]), 100.0)

    def test_momentum_snapshot_reports_trend(self):
        result = monitor.momentum_snapshot(candles(300, 240, mode="up"))
        self.assertTrue(result["known"])
        self.assertEqual(result["ema_trend"], "BULLISH")
        self.assertGreater(result["rsi"], 50)


class TestStatusChart(unittest.TestCase):
    def test_chart_renders_forward_scenario_paths_and_target_zones(self):
        session = {
            "breakout_levels": {"LONG": 64600.0, "SHORT": 55134.0},
            "forecast": {
                "4H": {
                    "bullish": {
                        "target_zone_low": 61200.0,
                        "target_zone_high": 62600.0,
                        "invalidation_price": 59455.0,
                        "horizon_candles": 6,
                        "confidence": 35,
                    },
                    "bearish": {
                        "target_zone_low": 58000.0,
                        "target_zone_high": 59023.0,
                        "invalidation_price": 61683.9,
                        "horizon_candles": 6,
                        "confidence": 55,
                    },
                }
            },
        }
        image = monitor.build_status_chart(candles(3600, 48), session)
        self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(image), 10000)


class TestScenarioEvaluation(unittest.TestCase):
    def setUp(self):
        self.generated_at = 1_700_000_000

    def build_frames(self, direction):
        bullish = direction == "LONG"
        mode = "up" if bullish else "down"
        four_hour = candles(
            14400, 80,
            start=self.generated_at - 80 * 14400 - 60,
            mode=mode,
        )
        level = (
            max(c["high"] for c in four_hour[-21:-1])
            if bullish else min(c["low"] for c in four_hour[-21:-1])
        )
        if bullish:
            four_hour[-1]["close"] = level + 1.0
            four_hour[-1]["high"] = level + 1.1
        else:
            four_hour[-1]["close"] = level - 1.0
            four_hour[-1]["low"] = level - 1.1

        hourly = candles(
            3600, 240,
            start=self.generated_at - 240 * 3600 - 30,
            mode=mode,
        )
        if bullish:
            hourly[-1].update({
                "open": level + 0.05,
                "high": level + 0.20,
                "low": level + 0.01,
                "close": level + 0.10,
            })
        else:
            hourly[-1].update({
                "open": level - 0.05,
                "high": level - 0.01,
                "low": level - 0.20,
                "close": level - 0.10,
            })

        fifteen = candles(
            900, 240,
            start=self.generated_at - 240 * 900 - 10,
            mode=mode,
        )
        return {
            "4H": four_hour,
            "1H": hourly,
            "15M": fifteen,
            "5M": [],
        }

    def test_long_requires_4h_breakout_1h_retest_and_15m_momentum(self):
        frames = self.build_frames("LONG")
        result = monitor.evaluate_scenarios(frames, self.generated_at)
        self.assertTrue(result["LONG"]["ready"])
        self.assertFalse(result["SHORT"]["ready"])
        self.assertEqual(
            set(result["LONG"]["checks"]),
            {"4H_BREAKOUT", "1H_RETEST", "15M_MOMENTUM"},
        )

    def test_short_requires_4h_breakout_1h_retest_and_15m_momentum(self):
        frames = self.build_frames("SHORT")
        result = monitor.evaluate_scenarios(frames, self.generated_at)
        self.assertTrue(result["SHORT"]["ready"])
        self.assertFalse(result["LONG"]["ready"])

    def test_5m_data_is_not_required_for_activation(self):
        frames = self.build_frames("LONG")
        frames["5M"] = []
        result = monitor.evaluate_scenarios(frames, self.generated_at)
        self.assertTrue(result["LONG"]["ready"])

    def test_wrong_direction_retest_blocks_activation(self):
        frames = self.build_frames("LONG")
        level = result_level = max(c["high"] for c in frames["4H"][-21:-1])
        frames["1H"][-1].update({
            "open": level - 0.05,
            "high": level - 0.01,
            "low": level - 0.20,
            "close": level - 0.10,
        })
        result = monitor.evaluate_scenarios(frames, self.generated_at)
        self.assertFalse(result["LONG"]["ready"])

    def test_missing_hourly_retest_blocks_activation(self):
        frames = self.build_frames("LONG")
        frames["1H"] = []
        result = monitor.evaluate_scenarios(frames, self.generated_at)
        self.assertFalse(result["LONG"]["ready"])
        self.assertFalse(result["LONG"]["checks"]["1H_RETEST"]["known"])

    def test_15m_momentum_must_close_after_hourly_retest(self):
        frames = self.build_frames("LONG")
        frames["15M"] = candles(
            900, 240,
            start=self.generated_at - 240 * 900 - 1800,
            mode="up",
        )
        result = monitor.evaluate_scenarios(frames, self.generated_at)
        self.assertFalse(result["LONG"]["ready"])
        self.assertFalse(result["LONG"]["checks"]["15M_MOMENTUM"]["known"])

    def test_pre_report_4h_breakout_cannot_activate(self):
        frames = self.build_frames("LONG")
        frames["4H"] = candles(
            14400, 80,
            start=self.generated_at - 80 * 14400 - 14400 - 120,
            mode="up",
        )
        level = max(c["high"] for c in frames["4H"][-21:-1])
        frames["4H"][-1]["close"] = level + 1.0
        frames["4H"][-1]["high"] = level + 1.1
        result = monitor.evaluate_scenarios(frames, self.generated_at)
        self.assertFalse(result["LONG"]["ready"])
        self.assertFalse(result["LONG"]["checks"]["4H_BREAKOUT"]["known"])


class TestConditionalTradePlans(unittest.TestCase):
    def setUp(self):
        self.hourly = candles(3600, 240, mode="up")
        self.forecast = {
            "4H": {
                "bullish": {
                    "target_zone_low": 110.0,
                    "target_zone_high": 120.0,
                    "invalidation_price": 90.0,
                },
                "bearish": {
                    "target_zone_low": 80.0,
                    "target_zone_high": 90.0,
                    "invalidation_price": 130.0,
                },
            }
        }

    def test_builds_both_conditional_plans_with_risk_and_targets(self):
        plans = monitor.build_conditional_trade_plans(
            self.forecast,
            {"LONG": 100.0, "SHORT": 120.0},
            self.hourly,
        )
        for direction in ("LONG", "SHORT"):
            self.assertIn(plans[direction]["status"], ("CONDITIONAL", "LOW_RR"))
            self.assertLessEqual(
                plans[direction]["entry_zone_low"],
                plans[direction]["entry_price"],
            )
            self.assertGreaterEqual(
                plans[direction]["entry_zone_high"],
                plans[direction]["entry_price"],
            )
            self.assertIsNotNone(plans[direction]["stop_loss"])
            self.assertIsNotNone(plans[direction]["take_profit_1"])
            self.assertIsNotNone(plans[direction]["take_profit_2"])
            self.assertIsNotNone(plans[direction]["take_profit_3"])
            self.assertIn("tp1", plans[direction]["risk_reward"])

    def test_rejects_forecast_targets_on_wrong_side_of_entry(self):
        forecast = {
            "4H": {
                "bullish": {
                    "target_zone_low": 90.0,
                    "target_zone_high": 95.0,
                    "invalidation_price": 80.0,
                },
                "bearish": {
                    "target_zone_low": 80.0,
                    "target_zone_high": 90.0,
                    "invalidation_price": 130.0,
                },
            }
        }
        plans = monitor.build_conditional_trade_plans(
            forecast,
            {"LONG": 100.0, "SHORT": 120.0},
            self.hourly,
        )
        self.assertEqual(plans["LONG"]["status"], "UNAVAILABLE")
        self.assertIn("geometry", plans["LONG"]["reason"])


class TestReportBreakoutLevels(unittest.TestCase):
    def test_reads_same_frozen_levels_as_daily_report(self):
        report = {
            "forecast": {
                "timeframes": {
                    "4H": {
                        "bullish": {"breakout_level": 64600.0},
                        "bearish": {"breakout_level": 55134.0},
                    }
                }
            }
        }
        self.assertEqual(
            monitor.report_breakout_levels(report),
            {"LONG": 64600.0, "SHORT": 55134.0},
        )

    def test_rejects_missing_levels_instead_of_recalculating(self):
        with self.assertRaisesRegex(ValueError, "missing frozen 4H breakout levels"):
            monitor.report_breakout_levels({"forecast": {"timeframes": {"4H": {}}}})

    def test_rejects_invalid_level_order(self):
        report = {
            "forecast": {
                "timeframes": {
                    "4H": {
                        "bullish": {"breakout_level": 55000.0},
                        "bearish": {"breakout_level": 56000.0},
                    }
                }
            }
        }
        with self.assertRaisesRegex(ValueError, "invalid ordering"):
            monitor.report_breakout_levels(report)


class TestSession(unittest.TestCase):
    def test_no_scenario_activated_is_recorded_at_expiry(self):
        report = {
            "analysis_id": "test-report",
            "forecast": {"timeframes": {}},
        }
        generated = datetime(2026, 11, 23, 4, 0, tzinfo=timezone.utc).timestamp()
        state = {"current_session": None, "history": [], "notification_ids": []}
        with patch.object(monitor, "send_telegram", return_value=True):
            session = monitor.process_session(
                report, generated, state,
                now_timestamp=monitor.next_baku_0800_timestamp(generated) + 1,
                candles_by_tf={},
            )
        self.assertEqual(session["status"], "NO_SCENARIO_ACTIVATED")
        self.assertEqual(state["history"][-1]["status"], "NO_SCENARIO_ACTIVATED")


    def test_session_is_preserved_across_new_reports_when_breakout_levels_match(self):
        generated = 1_700_000_000
        forecast = {
            "4H": {
                "bullish": {
                    "breakout_level": 110.0,
                    "target_zone_low": 115.0,
                    "target_zone_high": 120.0,
                    "invalidation_price": 100.0,
                },
                "bearish": {
                    "breakout_level": 90.0,
                    "target_zone_low": 80.0,
                    "target_zone_high": 85.0,
                    "invalidation_price": 100.0,
                },
            }
        }
        report_one = {
            "analysis_id": "analysis-one",
            "forecast": {"timeframes": forecast},
        }
        report_two = {
            "analysis_id": "analysis-two",
            "forecast": {"timeframes": forecast},
        }
        four_hour = candles(
            14400, 21,
            start=generated - 21 * 14400,
            mode="flat",
        )
        state = {"current_session": None, "history": [], "notification_ids": []}
        frames = {"4H": four_hour, "1H": [], "15M": [], "5M": []}

        first = monitor.process_session(
            report_one, generated, state,
            now_timestamp=generated + 120,
            candles_by_tf=frames,
        )
        second = monitor.process_session(
            report_two, generated + 900, state,
            now_timestamp=generated + 1020,
            candles_by_tf=frames,
        )

        self.assertIs(first, second)
        self.assertEqual(second["analysis_id"], "analysis-two")
        self.assertEqual(
            second["analysis_ids"],
            ["analysis-one", "analysis-two"],
        )
        self.assertEqual(second["status"], "ACTIVE")


class TestTelegramStatusControls(unittest.TestCase):
    def test_periodic_status_is_disabled_by_default(self):
        state = {}
        session = {"status": "ACTIVE", "latest_checks": {}}
        with patch.object(monitor, "send_telegram") as sender:
            monitor.send_periodic_status(session, state)
        sender.assert_not_called()

    def test_status_command_can_enable_updates_for_configured_chat(self):
        state = {}
        updates = [{
            "update_id": 101,
            "message": {
                "chat": {"id": 12345},
                "text": "/status_on",
            },
        }]
        with patch.dict("os.environ", {"TELEGRAM_CHAT_ID": "12345"}), \
             patch.object(monitor, "telegram_get_updates", return_value=updates), \
             patch.object(monitor, "send_telegram", return_value=True):
            monitor.poll_telegram_commands(state)
        self.assertTrue(state["status_updates_enabled"])
        self.assertEqual(state["telegram_update_offset"], 102)

    def test_periodic_status_is_sent_once_per_new_closed_candle(self):
        state = {"status_updates_enabled": True}
        session = {
            "status": "ACTIVE",
            "analysis_id": "test-report",
            "scenarios": {
                "LONG": {"status": "WAITING"},
                "SHORT": {"status": "WAITING"},
            },
            "latest_checks": {
                "LONG": {"observed_timestamp": 1800, "observed_price": 60000.0,
                         "checks": {"4H_BREAKOUT": {"known": True, "met": False},
                                    "15M_MOMENTUM": {"known": True, "met": True},
                                    "1H_RETEST": {"known": True, "met": True}}},
                "SHORT": {"observed_timestamp": 1800, "observed_price": 60000.0,
                          "checks": {"4H_BREAKOUT": {"known": True, "met": False},
                                     "15M_MOMENTUM": {"known": True, "met": True},
                                     "1H_RETEST": {"known": True, "met": True}}},
            },
        }
        with patch.object(monitor, "send_telegram", return_value=True) as sender:
            monitor.send_periodic_status(session, state)
            monitor.send_periodic_status(session, state)
        sender.assert_called_once()
        self.assertEqual(state["status_update_last_candle"], 1800)

    def test_periodic_status_uses_chart_photo_when_confirmed_candles_exist(self):
        state = {"status_updates_enabled": True}
        session = {
            "status": "ACTIVE",
            "analysis_id": "test-report",
            "breakout_levels": {"LONG": 65000.0, "SHORT": 62000.0},
            "scenarios": {
                "LONG": {"status": "WAITING"},
                "SHORT": {"status": "WAITING"},
            },
            "latest_checks": {
                "LONG": {"observed_timestamp": 1800, "observed_price": 64000.0,
                         "checks": {"4H_BREAKOUT": {"known": True, "met": False}}},
                "SHORT": {"observed_timestamp": 1800, "observed_price": 64000.0,
                          "checks": {"4H_BREAKOUT": {"known": True, "met": False}}},
            },
        }
        hourly_candles = candles(3600, 5, start=600, mode="up")
        with patch.object(monitor, "build_status_chart", return_value=b"png") as chart, \
             patch.object(monitor, "send_telegram_photo", return_value=True) as photo, \
             patch.object(monitor, "send_telegram") as text_sender:
            monitor.send_periodic_status(session, state, chart_candles=hourly_candles)
        chart.assert_called_once_with(hourly_candles, session)
        photo.assert_called_once()
        text_sender.assert_not_called()
        self.assertEqual(state["status_update_last_candle"], 1800)

    def test_finalized_session_does_not_send_periodic_status(self):
        state = {"status_updates_enabled": True}
        session = {"status": "NO_SCENARIO_ACTIVATED", "latest_checks": {}}
        with patch.object(monitor, "send_telegram") as sender:
            monitor.send_periodic_status(session, state)
        sender.assert_not_called()


class TestScenarioPerformance(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.observations_path = self.root / "observations.json"
        self.outcomes_path = self.root / "outcomes.json"
        self.report_path = self.root / "performance.json"
        self.entry_time = 1_700_000_000

    def tearDown(self):
        self.temp_dir.cleanup()

    def active_session(self):
        return {
            "analysis_id": "performance-test",
            "status": "ACTIVE",
            "scenarios": {
                "LONG": {"status": "WAITING", "activation": None},
                "SHORT": {"status": "WAITING", "activation": None},
            },
            "latest_checks": {
                "LONG": {
                    "observed_timestamp": self.entry_time,
                    "observed_price": 100.0,
                    "checks": {
                        "4H_BREAKOUT": {"known": True, "met": True, "level": 99.0},
                        "15M_MOMENTUM": {"known": True, "met": True},
                        "1H_RETEST": {"known": True, "met": False},
                    },
                },
                "SHORT": {
                    "observed_timestamp": self.entry_time,
                    "observed_price": 100.0,
                    "checks": {
                        "4H_BREAKOUT": {"known": True, "met": False, "level": 90.0},
                        "15M_MOMENTUM": {"known": True, "met": False},
                        "1H_RETEST": {"known": True, "met": False},
                    },
                },
            },
        }

    def test_observations_are_deduplicated_and_near_miss_is_labeled(self):
        session = self.active_session()
        self.assertTrue(performance.record_observation(session, self.observations_path))
        self.assertFalse(performance.record_observation(session, self.observations_path))
        store = performance.read_store(self.observations_path, {})
        self.assertEqual(len(store["records"]), 1)
        self.assertEqual(
            store["records"][0]["scenarios"]["LONG"]["classification"],
            "UNCONFIRMED_BREAKOUT_NEAR_MISS",
        )

    def test_activation_outcomes_resolve_all_forward_horizons(self):
        session = self.active_session()
        session["scenarios"]["LONG"] = {
            "status": "ACTIVATED",
            "activation": {
                "timestamp_unix": self.entry_time,
                "price": 100.0,
                "checks": {"4H_BREAKOUT": {"level": 99.0}},
            },
        }
        five_minute = []
        for index in range(288):
            close = 100.0 + index * 0.01
            five_minute.append({
                "timestamp": self.entry_time + index * 300,
                "open": close,
                "high": close + 0.5,
                "low": close - 0.5,
                "close": close,
                "volume": 1.0,
            })
        four_hour = [{
            "timestamp": self.entry_time,
            "open": 100.0,
            "high": 101.0,
            "low": 99.5,
            "close": 100.5,
            "volume": 1.0,
        }]
        store = performance.update_outcomes(
            session,
            {"5M": five_minute, "4H": four_hour},
            self.outcomes_path,
            now_timestamp=self.entry_time + 86400,
        )
        activated = [item for item in store["records"] if item["kind"] == "ACTIVATED"]
        self.assertEqual(len(activated), 1)
        self.assertTrue(all(item["resolved"] for item in activated[0]["windows"].values()))
        self.assertEqual(activated[0]["breakout_assessment"]["status"], "HELD_THROUGH_4H")

        report = performance.build_performance_report(
            {"records": []}, store, generated_at=self.entry_time + 86400
        )
        self.assertEqual(report["scenarios"]["LONG"]["activated_count"], 1)
        self.assertEqual(report["scenarios"]["LONG"]["horizons"]["24H"]["resolved_count"], 1)

    def test_near_miss_candidate_is_not_counted_as_activation(self):
        session = self.active_session()
        store = performance.update_outcomes(
            session,
            {"5M": [], "4H": []},
            self.outcomes_path,
            now_timestamp=self.entry_time,
        )
        self.assertEqual(len(store["records"]), 1)
        self.assertEqual(store["records"][0]["kind"], "UNCONFIRMED_NEAR_MISS")
        report = performance.build_performance_report({"records": []}, store)
        self.assertEqual(report["scenarios"]["LONG"]["activated_count"], 0)
        self.assertEqual(report["scenarios"]["LONG"]["near_miss_candidate_count"], 1)
        self.assertEqual(report["scenarios"]["LONG"]["near_miss_horizons"]["4H"]["resolved_count"], 0)


    def test_direction_report_includes_condition_rates_and_comparison(self):
        observations = {"records": []}
        for index in range(4):
            observations["records"].append({
                "record_id": f"sample:{index}",
                "scenarios": {
                    "LONG": {
                        "status": "WAITING",
                        "classification": (
                            "CONFIRMATIONS_READY_BREAKOUT_PENDING" if index == 0 else "WAITING"
                        ),
                        "near_miss": False,
                        "checks": {
                            "4H_BREAKOUT": {"known": True, "met": index == 0},
                            "15M_MOMENTUM": {"known": True, "met": True},
                            "1H_RETEST": {"known": index != 3, "met": index != 3},
                        },
                    },
                    "SHORT": {
                        "status": "WAITING",
                        "classification": (
                            "UNCONFIRMED_BREAKOUT_NEAR_MISS" if index == 1 else "WAITING"
                        ),
                        "near_miss": index == 1,
                        "checks": {
                            "4H_BREAKOUT": {"known": True, "met": index == 1},
                            "15M_MOMENTUM": {"known": True, "met": index != 1},
                            "1H_RETEST": {"known": True, "met": index != 1},
                        },
                    },
                },
            })
        outcomes = {"records": []}
        report = performance.build_performance_report(
            observations, outcomes, generated_at=self.entry_time
        )
        long_report = report["scenarios"]["LONG"]
        short_report = report["scenarios"]["SHORT"]
        self.assertEqual(long_report["monitoring_observations"], 4)
        self.assertEqual(
            long_report["condition_statistics"]["15M_MOMENTUM"]["pass_rate_pct"],
            100.0,
        )
        self.assertEqual(
            long_report["condition_statistics"]["1H_RETEST"]["known_count"],
            3,
        )
        self.assertEqual(
            long_report["confirmations_ready_breakout_pending_observation_count"],
            1,
        )
        self.assertEqual(
            short_report["near_miss_observation_count"],
            1,
        )
        self.assertEqual(
            report["direction_comparison"]["by_horizon"]["4H"][
                "higher_average_forward_return_direction"
            ],
            "INSUFFICIENT_DATA",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
