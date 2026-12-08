
import json
import math
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .market_features import build_market_features, prepare_market_features
from .pattern_recognition import detect_chart_patterns
from .vision_provider import ask_openrouter_vision
from .vision_prompt import build_btc_analysis_prompt
from .paper_trading import load_ledger
from .telegram_report import send_telegram_chart_report
from .tradingview_chart import render_tradingview_chart
from .btc_scenario_monitor import (
    build_conditional_trade_plans,
    okx_candles,
    report_breakout_levels,
)


ROOT_DIR = Path(__file__).resolve().parents[3]

ARCHIVE_DIR = ROOT_DIR / "Data" / "Archive"
SIGNAL_DIR = ROOT_DIR / "Data" / "Signals"
OUTPUT_DIR = ROOT_DIR / "Reports"

DATA_FILES = {
    "4H": ARCHIVE_DIR / "BTC_USDT_SPOT_4H.csv",
    "15M": ARCHIVE_DIR / "BTC_USDT_SPOT_15m.csv",
    "5M": ARCHIVE_DIR / "BTC_USDT_SPOT_5m.csv",
}

CURRENT_SIGNAL_FILE = SIGNAL_DIR / "current_btc_signal.json"
STATE_FILE = SIGNAL_DIR / "daily_btc_analysis_state.json"
ANALYSIS_HISTORY_FILE = SIGNAL_DIR / "btc_analysis_history.json"

CHART_FILE = OUTPUT_DIR / "BTC_4H_Vision_Chart.png"
CONTEXT_FILE = OUTPUT_DIR / "BTC_MultiTF_Market_Context.json"
VISION_REPORT_FILE = OUTPUT_DIR / "BTC_4H_Vision_Report.json"
VISION_RAW_FILE = OUTPUT_DIR / "BTC_4H_Vision_Raw.txt"

TIMEFRAME_INTERVALS_MS = {
    "4H": 4 * 60 * 60 * 1000,
    "1H": 60 * 60 * 1000,
    "15M": 15 * 60 * 1000,
    "5M": 5 * 60 * 1000,
}

MAX_DATA_AGE_MINUTES = {
    "4H": 8 * 60,
    "1H": 90,
    "15M": 30,
    "5M": 10,
}

MAX_CHART_CANDLES = 120

MAX_CONTEXT_CANDLES = {
    "4H": 32,
    "1H": 32,
    "15M": 20,
    "5M": 20,
}

CONTEXT_CANDLE_COLUMNS = (
    "open",
    "high",
    "low",
    "close",
    "volume",
    "ema_20",
    "ema_50",
    "ema_200",
    "rsi_14",
    "atr_14",
    "adx_14",
    "plus_di",
    "minus_di",
    "relative_volume",
    "swing_high",
    "swing_low",
    "market_structure",
    "support",
    "resistance",
    "ema_trend",
    "bos_bullish",
    "bos_bearish",
    "choch_bullish",
    "choch_bearish",
    "structure_bias",
    "liquidity_sweep_high",
    "liquidity_sweep_low",
    "fvg_bullish_low",
    "fvg_bullish_high",
    "fvg_bearish_low",
    "fvg_bearish_high",
    "last_bullish_ob_low",
    "last_bullish_ob_high",
    "last_bearish_ob_low",
    "last_bearish_ob_high",
    "bb_upper",
    "bb_middle",
    "bb_lower",
    "macd",
    "macd_signal",
    "macd_histogram",
    "vwap_utc",
)

SCHEMA_VERSION = "2.0"


def utc_now():
    return datetime.now(timezone.utc)


def atomic_write_text(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(content, encoding="utf-8")
    temporary_path.replace(path)


def atomic_write_json(path, data):
    atomic_write_text(
        path,
        json.dumps(
            data,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        ),
    )


def json_safe(value):
    if value is None:
        return None

    if isinstance(value, dict):
        return {
            str(key): json_safe(item)
            for key, item in value.items()
        }

    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]

    if isinstance(value, (pd.Timestamp, datetime)):
        timestamp = value
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        return timestamp.astimezone(timezone.utc).isoformat()

    if hasattr(value, "item"):
        value = value.item()

    if isinstance(value, bool):
        return value

    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return None
        if number.is_integer():
            return int(number)
        return number

    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass

    return str(value)


def safe_float(value, field_name, allow_none=False):
    if value is None and allow_none:
        return None

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be numeric.")

    number = float(value)

    if not math.isfinite(number):
        raise ValueError(f"{field_name} must be finite.")

    return number


def normalize_market_data(df, timeframe):
    required_columns = {
        "timestamp", "open", "high", "low", "close", "volume"
    }

    missing = required_columns.difference(df.columns)
    if missing:
        raise ValueError(
            f"{timeframe}: missing candle columns: {sorted(missing)}"
        )

    data = df.copy()

    data["timestamp"] = pd.to_numeric(
        data["timestamp"], errors="raise"
    )

    for column in ("open", "high", "low", "close", "volume"):
        data[column] = pd.to_numeric(data[column], errors="raise")

    if data["timestamp"].isna().any():
        raise ValueError(f"{timeframe}: null timestamps.")

    if data["timestamp"].duplicated().any():
        raise ValueError(f"{timeframe}: duplicate timestamps.")

    data = data.sort_values("timestamp").reset_index(drop=True)

    if data.empty:
        raise ValueError(f"{timeframe}: empty candle data.")

    numeric_columns = [
        "timestamp", "open", "high", "low", "close", "volume"
    ]

    for column in numeric_columns:
        if not data[column].apply(
            lambda value: math.isfinite(float(value))
        ).all():
            raise ValueError(
                f"{timeframe}: non-finite values in {column}."
            )

    if (data[["open", "high", "low", "close"]] <= 0).any().any():
        raise ValueError(f"{timeframe}: prices must be positive.")

    if (data["volume"] < 0).any():
        raise ValueError(f"{timeframe}: negative volume.")

    invalid = (
        (data["high"] < data["low"])
        | (data["high"] < data["open"])
        | (data["high"] < data["close"])
        | (data["low"] > data["open"])
        | (data["low"] > data["close"])
    )

    if invalid.any():
        raise ValueError(f"{timeframe}: invalid OHLC geometry.")

    return data


def filter_closed_candles(df, timeframe, now):
    interval_ms = TIMEFRAME_INTERVALS_MS[timeframe]
    now_ms = int(now.timestamp() * 1000)
    current_open = (now_ms // interval_ms) * interval_ms

    closed = df[df["timestamp"] < current_open].copy()

    if closed.empty:
        raise ValueError(f"{timeframe}: no closed candles.")

    return closed.reset_index(drop=True)


def get_data_freshness(df, timeframe, now):
    interval_ms = TIMEFRAME_INTERVALS_MS[timeframe]
    latest_timestamp = int(df.iloc[-1]["timestamp"])

    latest_open = pd.to_datetime(
        latest_timestamp, unit="ms", utc=True
    )

    latest_close = latest_open + pd.Timedelta(
        milliseconds=interval_ms
    )

    age_minutes = (
        now - latest_close.to_pydatetime()
    ).total_seconds() / 60

    max_age = MAX_DATA_AGE_MINUTES[timeframe]

    return {
        "timeframe": timeframe,
        "latest_candle_open_utc": latest_open.isoformat(),
        "latest_candle_close_utc": latest_close.isoformat(),
        "age_minutes": round(age_minutes, 2),
        "max_age_minutes": max_age,
        "is_fresh": 0 <= age_minutes <= max_age,
    }


def get_interval_gaps(df, timeframe):
    interval_ms = TIMEFRAME_INTERVALS_MS[timeframe]
    differences = df["timestamp"].diff().dropna()
    gaps = differences[differences > interval_ms]

    return {
        "missing_interval_count": int(len(gaps)),
        "largest_interval_ms": (
            int(gaps.max()) if not gaps.empty else interval_ms
        ),
    }


def load_timeframe_data(timeframe, now):
    file_path = DATA_FILES[timeframe]

    if not file_path.is_file():
        raise FileNotFoundError(
            f"{timeframe} archive not found: {file_path}"
        )

    raw_data = normalize_market_data(
        pd.read_csv(file_path), timeframe
    )

    features = prepare_market_features(file_path)
    features = normalize_market_data(features, timeframe)
    closed = filter_closed_candles(features, timeframe, now)

    if len(closed) < 30:
        raise ValueError(
            f"{timeframe}: insufficient confirmed candle history."
        )

    freshness = get_data_freshness(closed, timeframe, now)
    gaps = get_interval_gaps(closed, timeframe)

    return {
        "data": closed,
        "freshness": freshness,
        "gaps": gaps,
        "raw_candle_count": len(raw_data),
        "closed_candle_count": len(closed),
    }


def load_live_timeframe_data(timeframe, candles, now):
    """Build the same validated feature context from live confirmed OKX candles."""
    if not candles:
        raise ValueError(f"{timeframe}: no confirmed live candles received.")

    raw = pd.DataFrame(candles)
    raw["timestamp"] = pd.to_numeric(raw["timestamp"], errors="raise") * 1000
    features = build_market_features(raw)
    features = normalize_market_data(features, timeframe)
    closed = filter_closed_candles(features, timeframe, now)

    if len(closed) < 205:
        raise ValueError(
            f"{timeframe}: at least 205 confirmed candles are required for EMA200 context."
        )

    freshness = get_data_freshness(closed, timeframe, now)
    gaps = get_interval_gaps(closed, timeframe)
    return {
        "data": closed,
        "freshness": freshness,
        "gaps": gaps,
        "raw_candle_count": len(raw),
        "closed_candle_count": len(closed),
    }


def build_timeframe_context(timeframe, result):
    df = result["data"]
    recent = []

    available_columns = [
        column
        for column in CONTEXT_CANDLE_COLUMNS
        if column in df.columns
    ]

    for _, row in df.tail(MAX_CONTEXT_CANDLES[timeframe]).iterrows():
        candle = {
            column: json_safe(row[column])
            for column in available_columns
        }

        candle["timestamp_utc"] = pd.to_datetime(
            int(row["timestamp"]), unit="ms", utc=True
        ).isoformat()

        recent.append(candle)

    return {
        "timeframe": timeframe,
        "source": "OKX",
        "freshness": result["freshness"],
        "data_quality": result["gaps"],
        "raw_candle_count": result["raw_candle_count"],
        "closed_candle_count": result["closed_candle_count"],
        "latest_confirmed_candle": recent[-1],
        "recent_confirmed_candles": recent,
        "latest_close": json_safe(df.iloc[-1]["close"]),
        "detected_chart_patterns": detect_chart_patterns(
            df.tail(120).reset_index(drop=True)
        ),
    }


def load_previous_signal():
    if not CURRENT_SIGNAL_FILE.is_file():
        return None

    try:
        signal = json.loads(
            CURRENT_SIGNAL_FILE.read_text(encoding="utf-8")
        )
    except (json.JSONDecodeError, OSError) as error:
        raise RuntimeError(
            f"Cannot read previous signal: {error}"
        ) from error

    if not isinstance(signal, dict):
        raise ValueError("Previous signal must be a JSON object.")

    schema_version = signal.get("schema_version")

    if schema_version is None:
        trade_setup = signal.get("trade_setup")

        is_legacy_inactive_signal = (
            signal.get("decision") == "WAIT"
            and isinstance(trade_setup, dict)
            and trade_setup.get("direction") == "NONE"
        )

        if is_legacy_inactive_signal:
            print(
                "WARNING: Ignoring legacy inactive signal "
                "without schema_version."
            )
            return None

        raise ValueError(
            "Legacy previous signal requires manual review."
        )

    if schema_version != SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported previous signal schema: {schema_version}"
        )

    required_fields = {
        "analysis_id",
        "generated_at",
        "symbol",
        "decision",
        "entry",
        "previous_signal_action",
        "open_trade_action",
        "open_trade_updated_levels",
    }

    missing = required_fields.difference(signal)

    if missing:
        raise ValueError(
            f"Previous signal missing fields: {sorted(missing)}"
        )

    if signal["symbol"] != "BTC-USDT":
        raise ValueError("Previous signal has unexpected symbol.")

    entry = signal.get("entry")
    # WAIT analyses are still part of the market-analysis lineage. They may
    # contain valid conditional scenarios even when no executable trade exists.
    return signal



def load_open_trades():
    ledger = load_ledger()

    if not isinstance(ledger, dict):
        raise ValueError("Paper-trading ledger must be a JSON object.")

    trades = ledger.get("trades", [])

    if not isinstance(trades, list):
        raise ValueError("Ledger trades must be a list.")

    opened = [
        trade for trade in trades
        if isinstance(trade, dict)
        and str(trade.get("status", "")).upper() == "OPEN"
    ]

    if len(opened) == 1:
        return opened[0]

    return opened or None


def calculate_4h_breakout_levels(results):
    """Calculate frozen breakout levels from the 20 prior confirmed 4H candles."""
    frame = results["4H"]["data"]
    previous = frame.iloc[:-1].tail(20)
    if len(previous) < 20:
        raise ValueError("At least 20 prior confirmed 4H candles are required for breakout levels.")
    return {
        "LONG": round(float(previous["high"].max()), 8),
        "SHORT": round(float(previous["low"].min()), 8),
    }


def build_multi_timeframe_context(results, now):
    timeframes = ("4H", "1H", "15M", "5M")
    contexts = {
        timeframe: build_timeframe_context(
            timeframe, results[timeframe]
        )
        for timeframe in timeframes
    }

    return {
        "symbol": "BTC-USDT",
        "source": "OKX",
        "analysis_trigger": "CONTINUOUS_15M_CLOSED_CANDLE",
        "analysis_time_utc": now.isoformat(),
        "scenario_activation": {
            "sequence": ["4H_BREAKOUT", "1H_RETEST", "15M_MOMENTUM"],
            "frozen_4h_breakout_levels": calculate_4h_breakout_levels(results),
            "note": "The breakout levels are fixed from the 20 completed 4H candles preceding the latest confirmed 4H candle.",
        },
        "timeframes": contexts,
        "data_status": {
            timeframe: results[timeframe]["freshness"]
            for timeframe in timeframes
        },
        "data_quality": {
            timeframe: results[timeframe]["gaps"]
            for timeframe in timeframes
        },
    }


def load_state():
    if not STATE_FILE.is_file():
        return {}

    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Cannot read analysis state: {error}") from error

    if not isinstance(state, dict):
        raise ValueError("Analysis state must be a JSON object.")

    return state


def get_candle_id(timestamp_ms):
    return str(int(timestamp_ms))


def baku_analysis_date(now=None):
    from zoneinfo import ZoneInfo

    reference = now or utc_now()
    return reference.astimezone(ZoneInfo("Asia/Baku")).date().isoformat()


def already_analyzed(candle_id=None, analysis_date=None):
    """Prevent duplicate analysis of the same confirmed 15-minute candle."""
    state = load_state()
    if candle_id is not None:
        return state.get("last_successful_15m_candle_id") == str(candle_id)
    target_date = analysis_date or baku_analysis_date()
    return state.get("last_successful_analysis_date_baku") == target_date


def save_successful_analysis(candle_id, analysis_id):
    state = load_state()

    state["last_successful_15m_candle_id"] = candle_id
    state["last_successful_analysis_id"] = analysis_id
    state["last_successful_analysis_utc"] = utc_now().isoformat()
    state["last_successful_analysis_date_baku"] = baku_analysis_date()

    atomic_write_json(STATE_FILE, state)


def append_analysis_history(analysis):
    """Persist a compact, append-only lineage of successive BTC analyses."""
    if ANALYSIS_HISTORY_FILE.is_file():
        try:
            history = json.loads(ANALYSIS_HISTORY_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(f"Cannot read BTC analysis history: {error}") from error
    else:
        history = {"schema_version": "1.0", "symbol": "BTC-USDT", "analyses": []}

    if not isinstance(history, dict) or not isinstance(history.get("analyses"), list):
        raise ValueError("BTC analysis history has an invalid structure.")

    analysis_id = analysis.get("analysis_id")
    if any(item.get("analysis_id") == analysis_id for item in history["analyses"] if isinstance(item, dict)):
        return

    history["analyses"].append({
        "analysis_id": analysis_id,
        "analysis_parent_id": analysis.get("analysis_parent_id"),
        "generated_at": analysis.get("generated_at"),
        "decision": analysis.get("decision"),
        "market_bias": analysis.get("market_bias"),
        "confidence": analysis.get("confidence"),
        "entry": analysis.get("entry"),
        "stop_loss": analysis.get("stop_loss"),
        "take_profit_1": analysis.get("take_profit_1"),
        "take_profit_2": analysis.get("take_profit_2"),
        "take_profit_3": analysis.get("take_profit_3"),
        "forecast": analysis.get("forecast"),
        "conditional_trade_plans": analysis.get("conditional_trade_plans"),
        "reasoning": analysis.get("reasoning"),
        "previous_signal_action": analysis.get("previous_signal_action"),
    })
    history["analyses"] = history["analyses"][-500:]
    history["updated_at"] = utc_now().isoformat()
    atomic_write_json(ANALYSIS_HISTORY_FILE, history)


def validate_timestamp(value, field_name, required=False):
    if value is None:
        if required:
            raise ValueError(f"{field_name} is required.")
        return None

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be an ISO timestamp.")

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"{field_name} is invalid.") from error

    if parsed.tzinfo is None or parsed.utcoffset().total_seconds() != 0:
        raise ValueError(f"{field_name} must use UTC.")

    return parsed


def validate_trade_geometry(direction, entry, stop, targets, label):
    if direction == "LONG":
        valid = (
            stop < entry
            and all(target > entry for target in targets)
            and targets[0] <= targets[1] <= targets[2]
        )
    elif direction == "SHORT":
        valid = (
            stop > entry
            and all(target < entry for target in targets)
            and targets[0] >= targets[1] >= targets[2]
        )
    else:
        raise ValueError(f"{label}: invalid direction.")

    if not valid:
        raise ValueError(f"{label}: invalid trade price geometry.")


def validate_frozen_4h_forecast_geometry(forecast_timeframes, market_context):
    """Reject 4H forecast zones that conflict with the frozen breakout levels."""
    if not isinstance(market_context, dict):
        raise ValueError("Market context is required to validate frozen 4H breakout levels.")

    activation = market_context.get("scenario_activation")
    frozen_levels = (
        activation.get("frozen_4h_breakout_levels")
        if isinstance(activation, dict) else None
    )
    if not isinstance(frozen_levels, dict):
        raise ValueError("Frozen 4H breakout levels are missing from market context.")

    long_level = safe_float(
        frozen_levels.get("LONG"),
        "frozen 4H LONG breakout level",
    )
    short_level = safe_float(
        frozen_levels.get("SHORT"),
        "frozen 4H SHORT breakout level",
    )
    if long_level <= short_level:
        raise ValueError("Frozen 4H breakout levels have invalid ordering.")

    timeframes = market_context.get("timeframes")
    four_hour_context = timeframes.get("4H") if isinstance(timeframes, dict) else None
    if not isinstance(four_hour_context, dict):
        raise ValueError("Confirmed 4H market context is missing.")

    latest_close = safe_float(
        four_hour_context.get("latest_close"),
        "4H latest confirmed close",
    )

    four_hour_forecast = forecast_timeframes.get("4H")
    if not isinstance(four_hour_forecast, dict):
        raise ValueError("4H forecast is missing.")

    bullish = four_hour_forecast.get("bullish")
    bearish = four_hour_forecast.get("bearish")
    if not isinstance(bullish, dict) or not isinstance(bearish, dict):
        raise ValueError("Both 4H forecast directions are required.")

    bullish_low = safe_float(bullish.get("target_zone_low"), "4H bullish target low")
    bullish_high = safe_float(bullish.get("target_zone_high"), "4H bullish target high")
    bullish_invalidation = safe_float(
        bullish.get("invalidation_price"),
        "4H bullish invalidation",
    )
    bullish_reference = max(latest_close, long_level)
    if bullish_low <= bullish_reference or bullish_high <= bullish_reference:
        raise ValueError(
            "4H bullish target zone must be above both latest close and frozen LONG breakout level."
        )
    if bullish_invalidation >= min(latest_close, long_level):
        raise ValueError(
            "4H bullish invalidation must be below both latest close and frozen LONG breakout level."
        )

    bearish_low = safe_float(bearish.get("target_zone_low"), "4H bearish target low")
    bearish_high = safe_float(bearish.get("target_zone_high"), "4H bearish target high")
    bearish_invalidation = safe_float(
        bearish.get("invalidation_price"),
        "4H bearish invalidation",
    )
    bearish_reference = min(latest_close, short_level)
    if bearish_high >= bearish_reference or bearish_low >= bearish_reference:
        raise ValueError(
            "4H bearish target zone must be below both latest close and frozen SHORT breakout level."
        )
    if bearish_invalidation <= max(latest_close, short_level):
        raise ValueError(
            "4H bearish invalidation must be above both latest close and frozen SHORT breakout level."
        )


def validate_vision_analysis(
    analysis, previous_signal, open_trade, market_context=None
):
    if not isinstance(analysis, dict):
        raise ValueError("AI response must be a JSON object.")

    required = {
        "schema_version", "symbol", "timeframes", "decision",
        "confidence", "market_bias", "entry", "stop_loss",
        "take_profit_1", "take_profit_2", "take_profit_3",
        "reasoning", "forecast", "main_risks", "data_limitations",
        "previous_signal_action", "open_trade_action",
        "open_trade_updated_levels",
    }

    missing = required.difference(analysis)
    if missing:
        raise ValueError(f"AI response missing fields: {sorted(missing)}")

    if analysis["schema_version"] != SCHEMA_VERSION:
        raise ValueError("Unsupported AI schema version.")

    if analysis["symbol"] != "BTC-USDT":
        raise ValueError("Unexpected AI symbol.")

    if analysis["timeframes"] != ["4H", "1H", "15M", "5M"]:
        raise ValueError("Unexpected AI timeframe list.")

    decision = analysis["decision"]
    if decision not in ("LONG", "SHORT", "WAIT"):
        raise ValueError("Decision must be LONG, SHORT, or WAIT.")

    if analysis["market_bias"] not in ("BULLISH", "BEARISH", "NEUTRAL"):
        raise ValueError("Invalid market bias.")

    confidence = safe_float(analysis["confidence"], "confidence")
    if not 0 <= confidence <= 100:
        raise ValueError("Confidence must be between 0 and 100.")

    if not isinstance(analysis["reasoning"], str) or not analysis["reasoning"].strip():
        raise ValueError("Reasoning must be a non-empty string.")

    for field in ("main_risks", "data_limitations"):
        if not isinstance(analysis[field], list):
            raise ValueError(f"{field} must be an array.")

    entry = analysis["entry"]
    if not isinstance(entry, dict):
        raise ValueError("entry must be an object.")

    entry_type = entry.get("entry_type", entry.get("type"))
    entry_price = entry.get("entry_price", entry.get("price"))
    zone_low = entry.get("entry_zone_low")
    zone_high = entry.get("entry_zone_high")
    expiry = entry.get(
        "entry_expires_at",
        entry.get("expires_at"),
    )

    if decision == "WAIT":
        if entry_type not in (None, "NONE"):
            raise ValueError("WAIT requires NONE entry type.")

        if any(value is not None for value in (
            entry_price, zone_low, zone_high,
            analysis["stop_loss"],
            analysis["take_profit_1"],
            analysis["take_profit_2"],
            analysis["take_profit_3"],
        )):
            raise ValueError("WAIT requires null trade prices.")

    else:
        if entry_type not in ("MARKET", "LIMIT"):
            raise ValueError("LONG/SHORT requires MARKET or LIMIT entry.")

        entry_price = safe_float(entry_price, "entry price")
        stop = safe_float(analysis["stop_loss"], "stop_loss")

        targets = [
            safe_float(analysis[field], field)
            for field in (
                "take_profit_1", "take_profit_2", "take_profit_3"
            )
        ]

        validate_trade_geometry(
            decision, entry_price, stop, targets, "new trade"
        )

        if zone_low is not None:
            zone_low = safe_float(zone_low, "entry zone low")
        if zone_high is not None:
            zone_high = safe_float(zone_high, "entry zone high")

        if (zone_low is None) != (zone_high is None):
            raise ValueError("Entry zone requires both low and high.")

        if zone_low is not None and (
            zone_low > zone_high or not zone_low <= entry_price <= zone_high
        ):
            raise ValueError("Invalid entry zone.")

        if entry_type == "LIMIT":
            validate_timestamp(expiry, "entry expiry", required=True)
        elif expiry is not None:
            validate_timestamp(expiry, "entry expiry")

    forecast = analysis["forecast"]
    if not isinstance(forecast, dict):
        raise ValueError("forecast must be an object.")

    forecast_timeframes = forecast.get("timeframes")
    expected_timeframes = ("4H", "15M", "5M")
    if not isinstance(forecast_timeframes, dict) or set(forecast_timeframes) != set(expected_timeframes):
        raise ValueError("Forecast must contain exactly 4H, 15M, and 5M.")

    validate_frozen_4h_forecast_geometry(
        forecast_timeframes,
        market_context,
    )

    market_timeframes = (
        market_context.get("timeframes", {})
        if isinstance(market_context, dict)
        else {}
    )

    for timeframe in expected_timeframes:
        timeframe_forecast = forecast_timeframes[timeframe]
        if not isinstance(timeframe_forecast, dict):
            raise ValueError(f"{timeframe} forecast must be an object.")

        latest_close = None
        timeframe_context = market_timeframes.get(timeframe)
        if isinstance(timeframe_context, dict):
            latest_close = safe_float(
                timeframe_context.get("latest_close"),
                f"{timeframe} latest close",
            )

        for direction in ("bullish", "bearish"):
            scenario = timeframe_forecast.get(direction)
            if not isinstance(scenario, dict):
                raise ValueError(
                    f"{timeframe} {direction} forecast must be an object."
                )

            low = safe_float(
                scenario.get("target_zone_low"),
                f"{timeframe} {direction} target zone low",
            )
            high = safe_float(
                scenario.get("target_zone_high"),
                f"{timeframe} {direction} target zone high",
            )
            invalidation = safe_float(
                scenario.get("invalidation_price"),
                f"{timeframe} {direction} invalidation price",
            )
            horizon = scenario.get("horizon_candles")
            confidence_value = safe_float(
                scenario.get("confidence"),
                f"{timeframe} {direction} forecast confidence",
            )
            trigger = scenario.get("trigger")

            if min(low, high, invalidation) <= 0 or low > high:
                raise ValueError(
                    f"{timeframe} {direction} forecast has invalid price levels."
                )
            if isinstance(horizon, bool) or not isinstance(horizon, int) or not 1 <= horizon <= 100:
                raise ValueError(
                    f"{timeframe} {direction} horizon must be an integer from 1 to 100."
                )
            if not 0 <= confidence_value <= 100:
                raise ValueError(
                    f"{timeframe} {direction} confidence must be from 0 to 100."
                )
            if not isinstance(trigger, str) or not trigger.strip():
                raise ValueError(
                    f"{timeframe} {direction} trigger must be a non-empty string."
                )

            if latest_close is not None:
                if direction == "bullish" and not (
                    low > latest_close and invalidation < latest_close
                ):
                    raise ValueError(
                        f"{timeframe} bullish forecast must target above and invalidate below latest close."
                    )
                if direction == "bearish" and not (
                    high < latest_close and invalidation > latest_close
                ):
                    raise ValueError(
                        f"{timeframe} bearish forecast must target below and invalidate above latest close."
                    )

    previous_action = analysis["previous_signal_action"]
    if previous_action not in ("NONE", "KEEP", "REPLACE", "CANCEL"):
        raise ValueError("Invalid previous signal action.")

    previous_has_active_trade_signal = (
        isinstance(previous_signal, dict)
        and previous_signal.get("decision") in ("LONG", "SHORT")
    )
    if not previous_has_active_trade_signal and previous_action != "NONE":
        raise ValueError("No active previous trade signal exists; action must be NONE.")

    if previous_has_active_trade_signal and previous_action == "NONE":
        raise ValueError("An active previous trade signal exists; AI must evaluate it.")

    open_action = analysis["open_trade_action"]
    if open_action not in ("NONE", "HOLD", "CLOSE", "UPDATE_LEVELS"):
        raise ValueError("Invalid open trade action.")

    if open_trade is None and open_action != "NONE":
        raise ValueError("No open trade exists; action must be NONE.")

    if open_trade is not None and open_action == "NONE":
        raise ValueError("Open trade exists; AI must evaluate it.")

    updated = analysis["open_trade_updated_levels"]
    if not isinstance(updated, dict):
        raise ValueError("Updated levels must be an object.")

    fields = (
        "stop_loss", "take_profit_1",
        "take_profit_2", "take_profit_3",
    )

    if any(field not in updated for field in fields):
        raise ValueError("Updated levels are incomplete.")

    if open_action != "UPDATE_LEVELS":
        if any(updated[field] is not None for field in fields):
            raise ValueError("Updated levels must be null unless updating.")
    else:
        if isinstance(open_trade, list):
            if len(open_trade) != 1:
                raise ValueError("Cannot update multiple open trades.")
            trade = open_trade[0]
        else:
            trade = open_trade

        direction = str(trade.get("direction", "")).upper()
        entry_reference = safe_float(
            trade.get("entry_reference_price", trade.get("entry_price")),
            "open trade entry",
        )

        current_stop = trade.get(
            "stop_loss_current",
            trade.get("stop_loss"),
        )

        current = {
            "stop_loss": current_stop,
            "take_profit_1": trade.get("take_profit_1"),
            "take_profit_2": trade.get("take_profit_2"),
            "take_profit_3": trade.get("take_profit_3"),
        }

        resolved = {}
        for field in fields:
            proposed = updated[field]
            if proposed is None:
                proposed = current[field]
            resolved[field] = safe_float(proposed, field)

        validate_trade_geometry(
            direction,
            entry_reference,
            resolved["stop_loss"],
            [
                resolved["take_profit_1"],
                resolved["take_profit_2"],
                resolved["take_profit_3"],
            ],
            "updated open trade",
        )

    return analysis


def extract_json_object(raw_content):
    content = raw_content.strip()

    if content.startswith("```"):
        lines = content.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        content = "\n".join(lines).strip()

    start = content.find("{")
    if start < 0:
        raise ValueError("No JSON object found in AI response.")

    result, end = json.JSONDecoder().raw_decode(content[start:])

    if content[start + end:].strip():
        raise ValueError("Unexpected text after AI JSON object.")

    return result


VISION_CANDLE_FIELDS = (
    "timestamp_utc", "open", "high", "low", "close", "volume",
    "ema_20", "ema_50", "ema_200", "rsi_14", "atr_14", "adx_14",
    "plus_di", "minus_di", "relative_volume", "market_structure",
    "support", "resistance", "ema_trend", "bos_bullish", "bos_bearish",
    "choch_bullish", "choch_bearish", "structure_bias",
    "liquidity_sweep_high", "liquidity_sweep_low",
    "fvg_bullish_low", "fvg_bullish_high",
    "fvg_bearish_low", "fvg_bearish_high",
    "last_bullish_ob_low", "last_bullish_ob_high",
    "last_bearish_ob_low", "last_bearish_ob_high",
    "macd", "macd_signal", "macd_histogram", "vwap_utc",
)


def compact_vision_context(market_context, previous_signal, open_trade):
    """Keep decision-relevant evidence while avoiding oversized prompts."""
    compact_timeframes = {}

    for timeframe in ("4H", "1H", "15M", "5M"):
        source = market_context["timeframes"][timeframe]
        candles = source.get("recent_confirmed_candles", [])
        compact_candles = [
            {
                key: candle[key]
                for key in VISION_CANDLE_FIELDS
                if key in candle
            }
            for candle in candles[-8:]
        ]

        patterns = []
        for pattern in source.get("detected_chart_patterns", [])[:5]:
            patterns.append({
                key: pattern.get(key)
                for key in (
                    "name", "direction", "status", "confidence",
                    "target", "invalidation", "trigger",
                )
                if key in pattern
            })

        compact_timeframes[timeframe] = {
            "timeframe": timeframe,
            "source": source.get("source", "OKX"),
            "freshness": source.get("freshness"),
            "data_quality": source.get("data_quality"),
            "closed_candle_count": source.get("closed_candle_count"),
            "latest_close": source.get("latest_close"),
            "latest_confirmed_candle": (
                compact_candles[-1] if compact_candles else {}
            ),
            "recent_confirmed_candles": compact_candles,
            "detected_chart_patterns": patterns,
        }

    return {
        "symbol": market_context.get("symbol", "BTC-USDT"),
        "source": market_context.get("source", "OKX"),
        "analysis_time_utc": market_context.get("analysis_time_utc"),
        "scenario_activation": market_context.get("scenario_activation"),
        "timeframes": compact_timeframes,
        "data_status": market_context.get("data_status"),
        "data_quality": market_context.get("data_quality"),
    }


def run_vision_analysis(market_context, previous_signal, open_trade):
    if not CHART_FILE.is_file():
        raise FileNotFoundError(f"Vision chart not found: {CHART_FILE}")

    vision_context = compact_vision_context(
        market_context, previous_signal, open_trade
    )
    prompt = build_btc_analysis_prompt(
        market_context=vision_context,
        previous_signal=previous_signal,
        open_trade=open_trade,
    )

    result = ask_openrouter_vision(
        image_path=CHART_FILE,
        prompt=prompt,
        response_validator=lambda candidate: validate_vision_analysis(
            candidate, previous_signal, open_trade, market_context
        ),
    )

    if not isinstance(result, dict):
        raise RuntimeError("Invalid vision provider response.")

    raw_content = result.get("content")

    if isinstance(raw_content, str) and raw_content.strip():
        atomic_write_text(VISION_RAW_FILE, raw_content)

    if result.get("status") != "success":
        raise RuntimeError(
            "Vision analysis failed: " + str(result.get("error"))
        )

    if not isinstance(raw_content, str) or not raw_content.strip():
        raise RuntimeError("AI returned empty content.")

    analysis = extract_json_object(raw_content)

    validate_vision_analysis(
        analysis, previous_signal, open_trade, market_context
    )

    analysis["analysis_id"] = str(uuid.uuid4())
    analysis["generated_at"] = utc_now().isoformat()
    analysis["model"] = result.get("model")

    return analysis


def build_rule_based_chart_analysis(results):
    """Build conditional chart scenarios from confirmed OKX features without issuing trades."""
    timeframe_settings = {
        "4H": {"horizon": 6, "atr_multiple": 1.5},
        "15M": {"horizon": 8, "atr_multiple": 1.2},
        "5M": {"horizon": 12, "atr_multiple": 1.0},
    }
    forecasts = {}

    for timeframe, settings in timeframe_settings.items():
        frame = results[timeframe]["data"].copy()
        latest = frame.iloc[-1]
        close = float(latest["close"])
        atr_value = latest.get("atr_14")
        try:
            atr = float(atr_value)
        except (TypeError, ValueError):
            atr = float("nan")
        if not math.isfinite(atr) or atr <= 0:
            previous_close = frame["close"].shift(1)
            true_range = pd.concat([
                frame["high"] - frame["low"],
                (frame["high"] - previous_close).abs(),
                (frame["low"] - previous_close).abs(),
            ], axis=1).max(axis=1)
            atr = float(true_range.tail(14).mean())
        if not math.isfinite(atr) or atr <= 0:
            raise ValueError(f"{timeframe}: cannot calculate a valid ATR for forecast.")

        prior = frame.iloc[:-1].tail(20)
        if prior.empty:
            raise ValueError(f"{timeframe}: insufficient candles for forecast triggers.")
        breakout_high = float(prior["high"].max())
        breakout_low = float(prior["low"].min())

        ema_trend = str(latest.get("ema_trend", "NEUTRAL")).upper()
        structure = str(latest.get("market_structure", "NEUTRAL")).upper()
        def optional_number(value):
            try:
                number = float(value)
                return number if math.isfinite(number) else None
            except (TypeError, ValueError):
                return None

        rsi = optional_number(latest.get("rsi_14"))
        macd_hist = optional_number(latest.get("macd_histogram"))
        bos_bull = str(latest.get("bos_bullish", False)).strip().lower() in ("true", "1")
        bos_bear = str(latest.get("bos_bearish", False)).strip().lower() in ("true", "1")

        bullish_score = 0
        bearish_score = 0
        bullish_score += 25 if ema_trend == "BULLISH" else 0
        bearish_score += 25 if ema_trend == "BEARISH" else 0
        bullish_score += 25 if structure in ("HH", "HL", "BULLISH") else 0
        bearish_score += 25 if structure in ("LH", "LL", "BEARISH") else 0
        bullish_score += 15 if rsi is not None and 50 < rsi < 70 else 0
        bearish_score += 15 if rsi is not None and 30 < rsi < 50 else 0
        bullish_score += 20 if macd_hist is not None and macd_hist > 0 else 0
        bearish_score += 20 if macd_hist is not None and macd_hist < 0 else 0
        bullish_score += 15 if bos_bull else 0
        bearish_score += 15 if bos_bear else 0

        multiple = settings["atr_multiple"]
        distance = max(atr * multiple, close * 0.001)
        if timeframe == "4H":
            bullish_anchor = max(close, breakout_high)
            bearish_anchor = min(close, breakout_low)
            bullish_target_low = bullish_anchor + distance * 0.65
            bullish_target_high = bullish_anchor + distance
            bullish_invalidation = min(close, breakout_high) - distance * 0.65
            bearish_target_low = bearish_anchor - distance
            bearish_target_high = bearish_anchor - distance * 0.65
            bearish_invalidation = max(close, breakout_low) + distance * 0.65
        else:
            bullish_target_low = close + distance * 0.65
            bullish_target_high = close + distance
            bullish_invalidation = close - distance * 0.65
            bearish_target_low = close - distance
            bearish_target_high = close - distance * 0.65
            bearish_invalidation = close + distance * 0.65

        forecasts[timeframe] = {
            "bullish": {
                "target_zone_low": round(bullish_target_low, 8),
                "target_zone_high": round(bullish_target_high, 8),
                "invalidation_price": round(bullish_invalidation, 8),
                "horizon_candles": settings["horizon"],
                "confidence": bullish_score,
                "breakout_level": round(breakout_high, 8),
                "trigger": (
                    f"بسته‌شدن کندل بالای سقف ۲۰ کندل قبلی ({breakout_high:.2f}) "
                    "و حفظ آن در پولبک"
                ),
            },
            "bearish": {
                "target_zone_low": round(bearish_target_low, 8),
                "target_zone_high": round(bearish_target_high, 8),
                "invalidation_price": round(bearish_invalidation, 8),
                "horizon_candles": settings["horizon"],
                "confidence": bearish_score,
                "breakout_level": round(breakout_low, 8),
                "trigger": (
                    f"بسته‌شدن کندل زیر کف ۲۰ کندل قبلی ({breakout_low:.2f}) "
                    "و ناموفق‌بودن بازپس‌گیری آن"
                ),
            },
        }

    four_hour = results["4H"]["data"].iloc[-1]
    bias = str(four_hour.get("ema_trend", "NEUTRAL")).upper()
    if bias not in ("BULLISH", "BEARISH"):
        bias = "NEUTRAL"

    return {
        "decision": "WAIT",
        "market_bias": bias,
        "confidence": None,
        "reasoning": (
            "سرویس تحلیل تصویری AI در دسترس نبود. مسیرهای زیر سناریوهای "
            "تکنیکالِ قانون‌محور بر اساس کندل‌های بسته‌شده OKX و ATR هستند؛ "
            "امتیاز همگرایی، احتمال آماری نیست. هیچ ورود معاملاتی صادر نشده است."
        ),
        "entry": {"entry_type": "NONE", "entry_price": None},
        "stop_loss": None,
        "take_profit_1": None,
        "take_profit_2": None,
        "take_profit_3": None,
        "forecast": {
            "source": "RULE_BASED_TECHNICAL",
            "timeframes": forecasts,
        },
        "main_risks": [
            "سناریوها با بسته‌شدن قیمت در سطوح فعال‌سازی معتبر می‌شوند.",
            "این سناریوها خروجی مدل AI یا احتمال آماری کالیبره‌شده نیستند.",
        ],
        "data_limitations": [
            "تحلیل تصویری AI به‌دلیل محدودیت سرویس اجرا نشد.",
        ],
    }


def attach_4h_breakout_levels(analysis, results):
    """Attach fixed 20-candle 4H breakout levels to both forecast directions."""
    levels = calculate_4h_breakout_levels(results)
    forecast = analysis.setdefault("forecast", {})
    timeframes = forecast.setdefault("timeframes", {})
    four_hour = timeframes.setdefault("4H", {})
    bullish = four_hour.setdefault("bullish", {})
    bearish = four_hour.setdefault("bearish", {})
    bullish["breakout_level"] = levels["LONG"]
    bearish["breakout_level"] = levels["SHORT"]
    return analysis


def run_daily_btc_analysis():
    now = utc_now()

    print("=" * 65)
    print("BTC MULTI-TIMEFRAME AI ANALYSIS")
    print("=" * 65)

    results = {}

    for timeframe in ("4H", "15M", "5M"):
        print(f"Loading {timeframe} market data...")
        results[timeframe] = load_timeframe_data(timeframe, now)

        freshness = results[timeframe]["freshness"]
        print(
            f"{timeframe}: {results[timeframe]['closed_candle_count']} "
            f"closed candles | age={freshness['age_minutes']}m"
        )

    print("Loading live 1H market data...")
    results["1H"] = load_live_timeframe_data("1H", okx_candles("1H"), now)
    print(
        f"1H: {results['1H']['closed_candle_count']} "
        f"closed candles | age={results['1H']['freshness']['age_minutes']}m"
    )

    stale = [
        timeframe for timeframe in ("4H", "1H", "15M", "5M")
        if not results[timeframe]["freshness"]["is_fresh"]
    ]

    if stale:
        raise RuntimeError(
            "Stale market data: " + ", ".join(stale)
        )

    latest_15m_open_ms = int(
        results["15M"]["data"].iloc[-1]["timestamp"]
    )

    latest_15m_close_ms = (
        latest_15m_open_ms + TIMEFRAME_INTERVALS_MS["15M"]
    )

    candle_id = get_candle_id(latest_15m_open_ms)

    if now.timestamp() * 1000 < latest_15m_close_ms:
        raise RuntimeError("Latest 15M candle is not closed.")

    analysis_date = baku_analysis_date(now)
    if already_analyzed(candle_id=candle_id):
        print(f"SKIPPED: BTC analysis already completed for 15M candle {candle_id}.")
        return {
            "status": "skipped",
            "reason": "15m_candle_already_analyzed",
            "analysis_date_baku": analysis_date,
            "candle_id": candle_id,
        }

    render_tradingview_chart(results, CHART_FILE)

    market_context = build_multi_timeframe_context(results, now)
    previous_signal = load_previous_signal()
    open_trade = load_open_trades()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    atomic_write_json(
        CONTEXT_FILE,
        {
            "market_context": market_context,
            "previous_signal": previous_signal,
            "open_trade": open_trade,
        },
    )

    print("Sending market context to AI...")

    ai_analysis_succeeded = False
    try:
        analysis = run_vision_analysis(
            market_context,
            previous_signal,
            open_trade,
        )
        ai_analysis_succeeded = True
    except Exception as error:
        print(
            "WARNING: Vision analysis unavailable; "
            "building clearly labeled rule-based chart scenarios. "
            f"Reason: {type(error).__name__}: {error}"
        )
        analysis = build_rule_based_chart_analysis(results)

    # Link this analysis to the exact report used as its predecessor.
    analysis["analysis_parent_id"] = (
        previous_signal.get("analysis_id") if previous_signal else None
    )
    # Freeze the same 20-candle 4H breakout levels in the report, chart, and monitor.
    analysis = attach_4h_breakout_levels(analysis, results)

    # Publish both directional retest plans only when 1H volatility and
    # forecast geometry support defensible entry, stop and target levels.
    try:
        hourly_frame = results["1H"]["data"]
        hourly_candles = [
            {
                "timestamp": int(row["timestamp"]) // 1000,
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]),
            }
            for _, row in hourly_frame.iterrows()
        ]
        analysis["conditional_trade_plans"] = build_conditional_trade_plans(
            analysis.get("forecast", {}).get("timeframes", {}),
            report_breakout_levels(analysis),
            hourly_candles,
        )
    except Exception as error:
        reason = f"1H conditional plan unavailable: {type(error).__name__}: {error}"
        analysis["conditional_trade_plans"] = {
            "LONG": {"status": "UNAVAILABLE", "reason": reason},
            "SHORT": {"status": "UNAVAILABLE", "reason": reason},
        }
        print(reason)

    # Render either validated AI scenarios or explicitly labeled technical fallback scenarios.
    render_tradingview_chart(results, CHART_FILE, analysis=analysis)

    # Deliver the chart even when the external vision provider is unavailable.
    telegram_result = send_telegram_chart_report(CHART_FILE, analysis, market_context)
    print(f"Telegram report sent: {telegram_result}")

    if ai_analysis_succeeded:
        append_analysis_history(analysis)
        atomic_write_json(VISION_REPORT_FILE, analysis)
        save_successful_analysis(candle_id, analysis["analysis_id"])
    else:
        print(
            "INFO: Rule-based chart was delivered; daily AI-success checkpoint "
            "was not advanced, so a later run can retry the AI analysis."
        )

    print("-" * 65)
    print("AI ANALYSIS COMPLETED" if ai_analysis_succeeded else "TECHNICAL FALLBACK CHART DELIVERED")
    print(f"Decision: {analysis['decision']}")
    print(f"Bias: {analysis['market_bias']}")
    if ai_analysis_succeeded:
        print(f"Confidence: {analysis['confidence']}")
        print(f"Analysis ID: {analysis['analysis_id']}")
        print(f"Report: {VISION_REPORT_FILE}")
    else:
        print("Forecast source: RULE_BASED_TECHNICAL")
        print("Trade decision remains WAIT; no trade levels were generated.")
    print("=" * 65)

    return {
        "status": "success" if ai_analysis_succeeded else "fallback_delivered",
        "analysis": analysis,
        "report_path": str(VISION_REPORT_FILE) if ai_analysis_succeeded else None,
        "context_path": str(CONTEXT_FILE),
        "candle_id": candle_id,
    }


if __name__ == "__main__":
    try:
        run_daily_btc_analysis()
    except Exception as error:
        print(f"ERROR: {type(error).__name__}: {error}")
        raise
