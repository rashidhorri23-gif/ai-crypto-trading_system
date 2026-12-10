"""Read-only audit of Kopyon trader data across supported futures sources.

This diagnostic is intentionally separate from the live Binance monitor. It
never changes Paper Trading state and never places exchange orders.
"""

import json
import os
import re
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests

API_ROOT = "https://api.kopyon.com/v5"
REQUEST_TIMEOUT = 30
MAX_ATTEMPTS = 3
PERIOD = "30D"
DEFAULT_SAMPLE_SIZE = 20
DEFAULT_AUDIT_WORKERS = 4
DEFAULT_MAX_API_REQUESTS = 1100
DEFAULT_DEEP_HISTORY_ROWS = 100
DEFAULT_HISTORY_PAGE_ROWS = 20
OUTPUT_DIR = Path(os.getenv("KOPYON_AUDIT_OUTPUT_DIR", "Data/Reports/KopyonMultiSourceAudit"))

SOURCE_CONFIGS = {
    "binance-copy-trading": {
        "label": "Binance Copy Trading",
        "leaderboard": {"period": PERIOD, "sortBy": "sharpeRatio", "order": "DESC", "page": 1, "rows": 20},
        "has_order_history": True,
    },
    "okx-copy-trading": {
        "label": "OKX Copy Trading",
        "leaderboard": {"sortBy": "overview", "page": 1, "rows": 20},
        "has_order_history": True,
    },
    "bybit-copy-trading": {
        "label": "Bybit Copy Trading",
        "leaderboard": {"period": PERIOD, "sortBy": "sharpeRatio", "page": 1, "rows": 20},
        "has_order_history": False,
    },
    "bitget-copy-trading": {
        "label": "Bitget Copy Trading",
        "leaderboard": {"period": PERIOD, "sortBy": "copierPnl", "page": 1, "rows": 20},
        "has_order_history": False,
    },
    "gate-copy-trading": {
        "label": "Gate Copy Trading",
        "leaderboard": {"period": PERIOD, "sortBy": "sharpeRatio", "page": 1, "rows": 50},
        "has_order_history": True,
    },
    "bingx-copy-trading": {
        "label": "BingX Copy Trading",
        "leaderboard": {"period": PERIOD, "sortBy": "sharpeRatio", "page": 1, "rows": 12},
        "has_order_history": True,
    },
    "mexc-copy-trading": {
        "label": "MEXC Copy Trading",
        "leaderboard": {"period": PERIOD, "sortBy": "pnl", "page": 1, "rows": 20},
        "has_order_history": False,
    },
    "kucoin-copy-trading": {
        "label": "KuCoin Copy Trading",
        "leaderboard": {"period": PERIOD, "sortBy": "pnl", "page": 1, "rows": 20},
        "has_order_history": False,
    },
}

EXIT_FIELD_TOKENS = (
    "takeprofit", "stoploss", "tpordpx", "slordpx", "tptrigger", "sltrigger", "triggerpx",
    "triggerprice", "positiontpsl", "reduceonly", "algoorder",
    "conditionalorder", "stoporder",
)


class KopyonAPIError(RuntimeError):
    pass


class KopyonAuditBudgetExceeded(KopyonAPIError):
    pass


class KopyonAuditClient:
    def __init__(self, api_key, session=None, max_requests=DEFAULT_MAX_API_REQUESTS):
        if isinstance(max_requests, bool) or int(max_requests) < 1:
            raise ValueError("max_requests must be a positive integer.")
        self.api_key = api_key
        self.session = session or requests.Session()
        self.max_requests = int(max_requests)
        self.request_count = 0
        self.budget_exhausted = False
        self.rate_limited_until = 0.0
        self._request_lock = threading.Lock()

    def get(self, source, endpoint, params=None):
        url = f"{API_ROOT}/{source}/{endpoint}"
        last_error = None
        for attempt in range(MAX_ATTEMPTS):
            with self._request_lock:
                if time.monotonic() < self.rate_limited_until:
                    remaining = max(1, int(self.rate_limited_until - time.monotonic()))
                    raise KopyonAPIError(
                        f"Kopyon API rate-limit circuit is open for {remaining}s; "
                        f"skipping {source}/{endpoint} without another request."
                    )
                if self.request_count >= self.max_requests:
                    self.budget_exhausted = True
                    raise KopyonAuditBudgetExceeded(
                        f"Kopyon API request budget exhausted ({self.max_requests})."
                    )
                self.request_count += 1
            try:
                response = self.session.get(
                    url,
                    headers={"X-API-KEY": self.api_key},
                    params=params or {},
                    timeout=REQUEST_TIMEOUT,
                )
                status = getattr(response, "status_code", 200)
                if status == 429:
                    retry_after = getattr(response, "headers", {}).get("Retry-After")
                    try:
                        delay = max(float(retry_after), 1.0)
                    except (TypeError, ValueError):
                        # A missing Retry-After can indicate a quota-level limit,
                        # not a short burst limit. Do not immediately retry it.
                        delay = 3600.0
                    with self._request_lock:
                        self.rate_limited_until = time.monotonic() + delay
                    raise KopyonAPIError(
                        f"Kopyon API returned HTTP 429 for {source}/{endpoint}; "
                        f"retry suppressed and circuit opened for {int(delay)} seconds."
                    )
                if status in {500, 502, 503, 504} and attempt < MAX_ATTEMPTS - 1:
                    time.sleep(2 ** (attempt + 1))
                    continue
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise KopyonAPIError(f"Unexpected response type from {source}/{endpoint}")
                if payload.get("error"):
                    raise KopyonAPIError(f"{source}/{endpoint}: {payload['error']}")
                data = payload.get("data")
                if not isinstance(data, dict):
                    raise KopyonAPIError(f"Missing data object from {source}/{endpoint}")
                return data
            except requests.exceptions.RequestException as error:
                last_error = error
                if attempt >= MAX_ATTEMPTS - 1:
                    raise
                time.sleep(2 ** (attempt + 1))
        raise KopyonAPIError(f"Request failed for {source}/{endpoint}: {last_error}")


def _safe_call(client, source, endpoint, params=None):
    try:
        return {"ok": True, "data": client.get(source, endpoint, params)}
    except Exception as error:  # Keep one unavailable endpoint from hiding other results.
        return {"ok": False, "error": f"{type(error).__name__}: {error}"}


def _as_number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _find_exit_fields(value, prefix=""):
    """Return only explicit TP/SL/trigger-related fields; never infer a price."""
    found = {}
    if isinstance(value, dict):
        for key, child in value.items():
            key_text = str(key)
            normalized = re.sub(r"[^a-z0-9]", "", key_text.lower())
            child_text = str(child).lower() if isinstance(child, (str, int, float)) else ""
            key_is_exit = any(token in normalized for token in EXIT_FIELD_TOKENS)
            value_is_exit_order_type = (
                normalized in {"ordertype", "type"}
                and any(token in child_text for token in ("take_profit", "stop_loss", "stop", "trigger"))
            )
            path = f"{prefix}.{key_text}" if prefix else key_text
            if key_is_exit or value_is_exit_order_type:
                if isinstance(child, (str, int, float, bool)) or child is None:
                    found[path] = child
                else:
                    found[path] = {"value_type": type(child).__name__}
            else:
                found.update(_find_exit_fields(child, path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.update(_find_exit_fields(child, f"{prefix}[{index}]"))
    return found


def _position_summary(position):
    roi = _as_number(position.get("roi"))
    return {
        "symbol": position.get("symbol"),
        "side": position.get("side"),
        "size": position.get("size"),
        "entry_price": position.get("entryPrice"),
        "mark_price": position.get("markPrice"),
        "leverage": position.get("leverage"),
        "roi_fraction": roi,
        "roi_percent": roi * 100.0 if roi is not None else None,
        "unrealized_pnl": position.get("unrealizedPnl"),
        "pnl_currency": position.get("pnlCurrency"),
        "margin": position.get("margin"),
        "position_id": position.get("positionId"),
        "opened_at": position.get("openedAt"),
        "exit_fields": _find_exit_fields(position),
        "raw": position,
    }


def _order_summary(order):
    return {
        "symbol": order.get("symbol"),
        "side": order.get("side"),
        "position_side": order.get("positionSide"),
        "order_type": order.get("orderType"),
        "price": order.get("price"),
        "trigger_price": order.get("triggerPx"),
        "reduce_only": order.get("reduceOnly"),
        "created_at": order.get("createdAt"),
        "updated_at": order.get("updatedAt"),
        "exit_fields": _find_exit_fields(order),
        "raw": order,
    }


def audit_trader(client, source, trader, config, observed_at=None):
    trader_id = str(trader.get("traderId") or "").strip()
    if not trader_id:
        return {"trader": trader, "error": "missing_trader_id"}

    result = {
        "source": source,
        "trader_id": trader_id,
        "name": trader.get("name"),
        "leaderboard": trader,
    }

    profile = _safe_call(client, source, "traderProfile", {"traderId": trader_id})
    result["profile"] = profile
    profile_data = (profile.get("data") or {}) if profile.get("ok") else {}
    profile_source_details = profile_data.get("sourceDetails") or {}
    result["profile_visibility"] = {
        "kind": profile_source_details.get("kind"),
        "days_active": profile_source_details.get("daysActive"),
        "positions_hidden": profile_source_details.get("positionsHidden"),
    }

    performance = _safe_call(
        client, source, "performance", {"traderId": trader_id, "period": PERIOD}
    )
    result["performance"] = performance

    open_result = _safe_call(client, source, "openPositions", {"traderId": trader_id})
    result["open_positions_response"] = open_result
    if open_result["ok"]:
        open_data = open_result["data"]
        positions = open_data.get("positions") or []
        result["open_positions"] = [_position_summary(item) for item in positions]
        result["positions_hidden"] = bool(open_data.get("hidden", False))
        result["hidden_position_count"] = open_data.get("hiddenPositions")
    else:
        result["open_positions"] = []
        result["positions_hidden"] = None
        result["hidden_position_count"] = None

    history = _safe_call(
        client, source, "positionHistory", {"traderId": trader_id, "rows": DEFAULT_HISTORY_PAGE_ROWS}
    )
    result["position_history_response"] = history
    if history["ok"]:
        history_data = history["data"]
        history_positions = history_data.get("positions") or []
        result["position_history"] = {
            "hidden": bool(history_data.get("hidden", False)),
            "rows_fetched": len(history_positions),
            "next_cursor_available": bool(history_data.get("nextCursor")),
            "statuses": _count_statuses(history_positions),
            "rows": history_positions,
        }
    else:
        result["position_history"] = {"error": history["error"], "rows": []}

    if config.get("has_order_history"):
        orders = _safe_call(
            client, source, "orderHistory", {"traderId": trader_id, "rows": DEFAULT_HISTORY_PAGE_ROWS}
        )
        result["order_history_response"] = orders
        if orders["ok"]:
            order_data = orders["data"]
            order_rows = order_data.get("orders") or []
            result["order_history"] = {
                "hidden": bool(order_data.get("hidden", False)),
                "rows_fetched": len(order_rows),
                "next_cursor_available": bool(order_data.get("nextCursor")),
                "rows": [_order_summary(item) for item in order_rows],
            }
        else:
            result["order_history"] = {"error": orders["error"], "rows": []}
    else:
        result["order_history"] = {
            "available": False,
            "reason": "Endpoint is not listed for this source in Kopyon documentation.",
            "rows": [],
        }

    result["copy_quality_assessment"] = assess_copy_quality(result, observed_at=observed_at)

    open_tp_sl_count = sum(
        1 for position in result.get("open_positions", [])
        if position.get("exit_fields")
    )
    order_rows = result.get("order_history", {}).get("rows", [])
    order_exit_count = sum(1 for order in order_rows if order.get("exit_fields"))
    result["tp_sl_audit"] = {
        "open_positions_with_explicit_exit_fields": open_tp_sl_count,
        "order_history_rows_with_exit_related_fields": order_exit_count,
        "open_positions_checked": len(result.get("open_positions", [])),
        "order_history_rows_checked": len(order_rows),
        "interpretation": _tp_sl_interpretation(
            result.get("open_positions", []), result.get("order_history", {})
        ),
    }
    return result


def _count_statuses(rows):
    counts = {}
    for row in rows:
        status = str(row.get("status") or "UNKNOWN").upper()
        counts[status] = counts.get(status, 0) + 1
    return counts


def _history_row_is_closed(row):
    status = str(row.get("status") or "").upper()
    if status in {"CLOSED", "CLOSE", "FINISHED", "COMPLETED"}:
        return True
    if status in {"OPEN", "ACTIVE", "NEW", "PENDING"}:
        return False
    return (
        (_as_number(row.get("closedAt")) or 0) > 0
        and (_as_number(row.get("closePrice")) or 0) > 0
        and (_as_number(row.get("closedVolume")) or 0) > 0
    )


def _history_row_pnl(row):
    value = _as_number(row.get("netPnl"))
    if value is not None:
        return value, "net"
    source_details = row.get("sourceDetails") or {}
    value = _as_number(source_details.get("netProfit"))
    if value is not None:
        return value, "net"
    value = _as_number(row.get("grossPnl"))
    if value is not None:
        return value, "gross"
    return None, None


def _is_supported_crypto_usdt_symbol(symbol):
    """Reject known tokenized equities, ETFs, indices, and non-crypto instruments."""
    text = str(symbol or "").upper().replace("/", "").replace("-", "").replace("_", "")
    if not text.endswith("USDT"):
        return False
    base = text[:-4]
    non_crypto_bases = {
        "NVDA", "TSLA", "AAPL", "AMZN", "META", "MSFT", "GOOGL", "GOOG",
        "COIN", "MSTR", "NFLX", "AMD", "INTC", "BABA", "PLTR", "ORCL",
        "SPY", "QQQ", "IWM", "DIA", "USO", "GLD", "SLV", "UNG",
    }
    return bool(base) and base not in non_crypto_bases and base.isalnum()


def assess_copy_quality(trader_result, observed_at=None, sample_size=20):
    """Classify a trader into A/B/C and separately assess immediate Paper Trade eligibility.

    Tier A: stronger evidence and metrics; can proceed to fresh-position entry checks.
    Tier B: promising but weaker/shorter evidence; watchlist only.
    Tier C: fails minimum quality or data-integrity requirements.
    This is read-only and never creates or alters Paper Trades.
    """
    observed_at = observed_at or datetime.now(timezone.utc)
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=timezone.utc)
    observed_at = observed_at.astimezone(timezone.utc)

    history = trader_result.get("position_history") or {}
    history_rows = history.get("rows") or []
    eligible_rows = []
    expected_pnl_currency = "USDC" if trader_result.get("source") == "hyperliquid" else "USDT"
    for row in history_rows:
        if not _history_row_is_closed(row):
            continue
        if str(row.get("pnlCurrency") or "").upper() != expected_pnl_currency:
            continue
        leverage = _as_number(row.get("leverage"))
        if leverage is None and trader_result.get("source") != "hyperliquid":
            continue
        if leverage is not None and leverage <= 0:
            continue
        pnl, pnl_basis = _history_row_pnl(row)
        if pnl is None:
            continue
        closed_at = _as_number(row.get("closedAt")) or _as_number(row.get("updatedAt")) or 0
        eligible_rows.append((closed_at, pnl, leverage, pnl_basis))

    eligible_rows.sort(key=lambda item: item[0], reverse=True)
    sample = eligible_rows[:sample_size]
    pnls = [item[1] for item in sample]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    win_rate = len(wins) / len(pnls) if pnls else None
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else None
    high_leverage_count = sum(
        1 for item in sample if item[2] is not None and item[2] > 10
    )
    leverage_data_complete = bool(sample) and all(item[2] is not None for item in sample)
    high_leverage_ratio = (
        high_leverage_count / len(sample) if sample and leverage_data_complete else None
    )
    known_leverages = [item[2] for item in sample if item[2] is not None]
    average_historical_leverage = (
        sum(known_leverages) / len(known_leverages) if known_leverages else None
    )
    at_or_below_10x_ratio = (
        sum(1 for value in known_leverages if value <= 10) / len(known_leverages)
        if known_leverages else None
    )
    pnl_bases = {item[3] for item in sample}
    pnl_basis = next(iter(pnl_bases)) if len(pnl_bases) == 1 else "mixed" if pnl_bases else None
    net_pnl = sum(pnls) if pnls else None
    gross_activity = sum(abs(value) for value in pnls)
    near_breakeven_floor = -(gross_activity * 0.02) if gross_activity else 0.0

    leaderboard = trader_result.get("leaderboard") or {}
    performance = (trader_result.get("performance") or {}).get("data") or {}
    max_drawdown = _as_number(leaderboard.get("maxDrawdown"))
    if max_drawdown is None:
        max_drawdown = _as_number(performance.get("maxDrawdown"))
    if max_drawdown is not None and max_drawdown > 1:
        max_drawdown /= 100.0

    leaderboard_win_rate = _as_number(leaderboard.get("winRate"))
    if leaderboard_win_rate is not None and leaderboard_win_rate > 1:
        leaderboard_win_rate /= 100.0

    sharpe = _as_number(leaderboard.get("sharpeRatio"))
    if sharpe is None:
        sharpe = _as_number(performance.get("sharpeRatio"))

    copier_pnl = _as_number(leaderboard.get("copierPnl"))
    if copier_pnl is None:
        copier_pnl = _as_number(performance.get("copierPnl"))
    copiers = _as_number(leaderboard.get("copiers"))

    common_reasons = []
    if history.get("hidden"):
        common_reasons.append("history_hidden")
    if len(sample) < 10:
        common_reasons.append("fewer_than_10_valid_closed_trades_in_native_currency")
    if win_rate is None or win_rate < 0.52:
        common_reasons.append("win_rate_below_52_percent")
    if net_pnl is None or net_pnl < near_breakeven_floor:
        common_reasons.append("recent_pnl_below_near_breakeven")
    if gross_loss > 0 and (profit_factor is None or profit_factor < 1.05):
        common_reasons.append("profit_factor_below_1_05")
    if max_drawdown is not None and max_drawdown > 0.35:
        common_reasons.append("max_drawdown_above_35_percent")
    if leaderboard_win_rate is not None and leaderboard_win_rate < 0.52:
        common_reasons.append("leaderboard_win_rate_below_52_percent")
    if sharpe is not None and sharpe <= 0:
        common_reasons.append("nonpositive_sharpe_ratio")
    if copier_pnl is not None and copier_pnl <= 0 and (copiers is None or copiers > 0):
        common_reasons.append("nonpositive_copier_pnl")

    tier_a_reasons = []
    if len(sample) < 20:
        tier_a_reasons.append("fewer_than_20_valid_closed_trades_in_native_currency")
    if sample and not leverage_data_complete:
        tier_a_reasons.append("historical_leverage_data_incomplete")
    if win_rate is None or win_rate < 0.55:
        tier_a_reasons.append("win_rate_below_55_percent")
    if net_pnl is None or net_pnl <= 0:
        tier_a_reasons.append("nonpositive_recent_pnl")
    if gross_loss > 0 and (profit_factor is None or profit_factor < 1.15):
        tier_a_reasons.append("profit_factor_below_1_15")
    if max_drawdown is not None and max_drawdown > 0.30:
        tier_a_reasons.append("max_drawdown_above_30_percent")
    if leaderboard_win_rate is not None and leaderboard_win_rate < 0.55:
        tier_a_reasons.append("leaderboard_win_rate_below_55_percent")
    if high_leverage_ratio is not None and high_leverage_ratio > 0.30:
        tier_a_reasons.append("historical_high_leverage_ratio_above_30_percent")

    if common_reasons:
        tier = "C"
        quality_reasons = common_reasons
    elif not tier_a_reasons:
        tier = "A"
        quality_reasons = []
    else:
        tier = "B"
        quality_reasons = tier_a_reasons

    profile_data = (trader_result.get("profile") or {}).get("data") or {}
    profile_details = profile_data.get("sourceDetails") or {}
    profile_hidden = profile_data.get("positionsHidden")
    if profile_hidden is None:
        profile_hidden = profile_details.get("positionsHidden")
    open_response = trader_result.get("open_positions_response") or {}
    open_data = open_response.get("data") or {}
    snapshot_hidden = open_data.get("hidden")
    portfolio_visible = None
    if profile_hidden is True or snapshot_hidden is True:
        portfolio_visible = False
    elif open_response.get("ok") and snapshot_hidden is False:
        portfolio_visible = True

    entry_ready_positions = []
    open_position_alerts = []
    entry_rejections = []
    if tier != "A":
        entry_rejections.append("tier_b_or_c_not_eligible_for_new_paper_trade")
    if portfolio_visible is not True:
        entry_rejections.append("portfolio_visibility_not_confirmed")
    elif not open_response.get("ok"):
        entry_rejections.append("open_position_snapshot_unavailable")
    else:
        raw_positions = open_data.get("positions") or []
        if not raw_positions:
            entry_rejections.append("no_open_positions")
        for position in raw_positions:
            leverage = _as_number(position.get("leverage"))
            roi = _as_number(position.get("roi"))
            position_is_open = True  # The position is present in the current openPositions snapshot.

            if roi is not None and roi < 0 and position_is_open:
                open_position_alerts.append({
                    "status": "OPEN_POSITION_IN_LOSS",
                    "symbol": position.get("symbol"),
                    "side": position.get("side"),
                    "leverage": leverage,
                    "roi_percent": roi * 100.0,
                    "unrealized_pnl": position.get("unrealizedPnl"),
                    "pnl_currency": position.get("pnlCurrency"),
                })

            position_reasons = []
            if leverage is None or leverage <= 0:
                position_reasons.append("leverage_missing_or_invalid")
            elif leverage > 10:
                position_reasons.append("leverage_above_10x")
            if str(position.get("pnlCurrency") or "").upper() != "USDT":
                position_reasons.append("pnl_currency_not_usdt")
            if not _is_supported_crypto_usdt_symbol(position.get("symbol")):
                position_reasons.append("non_crypto_or_unsupported_symbol")
            if roi is None:
                position_reasons.append("roi_missing")
            elif roi < 0:
                position_reasons.append("negative_roi_open_position_alert_only")
            elif roi == 0:
                position_reasons.append("roi_not_positive")
            elif roi >= 0.20:
                position_reasons.append("roi_at_or_above_20_percent")
            size = _as_number(position.get("size"))
            if size is not None and size <= 0:
                position_reasons.append("position_size_not_positive")

            if not position_reasons:
                entry_ready_positions.append({
                    "symbol": position.get("symbol"),
                    "side": position.get("side"),
                    "leverage": leverage,
                    "roi_percent": roi * 100.0,
                    "opened_at": position.get("openedAt"),
                    "position_status": "OPEN",
                })
            else:
                entry_rejections.extend(position_reasons)

    return {
        "tier": tier,
        "qualified": tier in {"A", "B"},
        "sample_size": len(sample),
        "required_sample_size": 20,
        "minimum_watchlist_sample_size": 10,
        "win_rate": win_rate,
        "pnl": net_pnl,
        "pnl_basis": pnl_basis,
        "pnl_currency": expected_pnl_currency,
        "profit_factor": profit_factor,
        "high_leverage_count": high_leverage_count,
        "high_leverage_ratio": high_leverage_ratio,
        "average_historical_leverage": average_historical_leverage,
        "at_or_below_10x_ratio": at_or_below_10x_ratio,
        "leverage_data_complete": leverage_data_complete,
        "max_drawdown": max_drawdown,
        "portfolio_visible": portfolio_visible,
        "quality_rejection_reasons": quality_reasons,
        "tier_a_reasons": tier_a_reasons,
        "common_rejection_reasons": common_reasons,
        "entry_ready": tier == "A" and bool(entry_ready_positions),
        "entry_ready_positions": entry_ready_positions,
        "open_position_alerts": open_position_alerts,
        "entry_policy": {
            "maximum_leverage": 10,
            "maximum_positive_roi_percent_exclusive": 20,
            "negative_roi_positions": "alert_only_no_new_paper_trade",
            "position_age_limit_minutes": None,
        },
        "entry_rejection_reasons": sorted(set(entry_rejections)),
    }

def _deep_history_metrics(rows, source, limit=DEFAULT_DEEP_HISTORY_ROWS):
    expected_currency = "USDC" if source == "hyperliquid" else "USDT"
    eligible = []
    for row in rows:
        if not _history_row_is_closed(row):
            continue
        if str(row.get("pnlCurrency") or "").upper() != expected_currency:
            continue
        leverage = _as_number(row.get("leverage"))
        if leverage is None or leverage <= 0:
            continue
        pnl, basis = _history_row_pnl(row)
        if pnl is None:
            continue
        closed_at = _as_number(row.get("closedAt")) or _as_number(row.get("updatedAt")) or 0
        eligible.append((closed_at, pnl, leverage, basis))
    eligible.sort(key=lambda item: item[0])
    sample = eligible[-limit:]
    pnls = [item[1] for item in sample]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    total_profit = sum(wins)
    total_loss = abs(sum(losses))
    equity = 0.0
    peak = 0.0
    realized_drawdown = 0.0
    losing_streak = 0
    max_losing_streak = 0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        realized_drawdown = max(realized_drawdown, peak - equity)
        if pnl < 0:
            losing_streak += 1
            max_losing_streak = max(max_losing_streak, losing_streak)
        else:
            losing_streak = 0
    bases = {item[3] for item in sample}
    leverages = [item[2] for item in sample]
    return {
        "valid_closed_trades": len(sample),
        "requested_trades": limit,
        "win_rate": len(wins) / len(sample) if sample else None,
        "pnl": sum(pnls) if pnls else None,
        "pnl_basis": next(iter(bases)) if len(bases) == 1 else "mixed" if bases else None,
        "profit_factor": total_profit / total_loss if total_loss > 0 else None,
        "average_win": sum(wins) / len(wins) if wins else None,
        "average_loss": sum(losses) / len(losses) if losses else None,
        "expectancy_per_trade": sum(pnls) / len(pnls) if pnls else None,
        "realized_peak_to_trough_drawdown": realized_drawdown if sample else None,
        "max_consecutive_losses": max_losing_streak if sample else None,
        "average_leverage": sum(leverages) / len(leverages) if leverages else None,
        "trades_above_10x": sum(1 for value in leverages if value > 10),
        "above_10x_ratio": sum(1 for value in leverages if value > 10) / len(leverages) if leverages else None,
    }


def deep_validate_tier_a_candidates(client, sources, max_trades=DEFAULT_DEEP_HISTORY_ROWS, observed_at=None):
    """Fetch paginated history for initial Tier A candidates only; never changes live state."""
    if isinstance(max_trades, bool) or int(max_trades) < 20 or int(max_trades) > 500:
        raise ValueError("deep history rows must be between 20 and 500")
    max_trades = int(max_trades)
    observed_at = observed_at or datetime.now(timezone.utc)
    for source_result in sources:
        source = source_result.get("source")
        page_size = DEFAULT_HISTORY_PAGE_ROWS
        for trader in source_result.get("traders", []):
            if (trader.get("copy_quality_assessment") or {}).get("tier") != "A":
                continue
            history = trader.get("position_history") or {}
            rows = list(history.get("rows") or [])
            response_data = ((trader.get("position_history_response") or {}).get("data") or {})
            cursor = response_data.get("nextCursor")
            seen_cursors = set()
            seen_ids = {str(row.get("positionId")) for row in rows if row.get("positionId") is not None}
            pages_fetched = 0
            fetch_error = None
            while len(rows) < max_trades and cursor and cursor not in seen_cursors and pages_fetched < 20:
                seen_cursors.add(cursor)
                params = {"traderId": trader.get("trader_id"), "rows": page_size, "cursor": cursor}
                try:
                    page = client.get(source, "positionHistory", params)
                except Exception as error:
                    fetch_error = type(error).__name__ + ": " + str(error)
                    break
                pages_fetched += 1
                page_rows = page.get("positions") or []
                for row in page_rows:
                    position_id = row.get("positionId")
                    if position_id is None or str(position_id) not in seen_ids:
                        rows.append(row)
                        if position_id is not None:
                            seen_ids.add(str(position_id))
                cursor = page.get("nextCursor")
                if not page_rows:
                    break
            history["rows"] = rows
            trader["position_history"] = history
            metrics = _deep_history_metrics(rows, source, max_trades)
            reassessment_input = dict(trader)
            reassessment_input["position_history"] = {"hidden": history.get("hidden", False), "rows": rows}
            reassessment = assess_copy_quality(reassessment_input, observed_at=observed_at, sample_size=max_trades)
            trader["deep_validation"] = {
                "requested_trades": max_trades,
                "raw_history_rows": len(rows),
                "additional_pages_fetched": pages_fetched,
                "next_cursor_available": bool(cursor),
                "complete": metrics["valid_closed_trades"] >= max_trades or not cursor,
                "fetch_error": fetch_error,
                "metrics": metrics,
                "reassessed_tier": reassessment.get("tier"),
                "reassessment_reasons": reassessment.get("quality_rejection_reasons") or [],
                "reassessed_assessment": reassessment,
            }
    return sources

def _tp_sl_interpretation(positions, order_history):
    open_fields = sum(1 for position in positions if position.get("exit_fields"))
    order_fields = sum(1 for order in order_history.get("rows", []) if order.get("exit_fields"))
    if open_fields:
        return "Explicit TP/SL or trigger-related fields were present in open-position payloads; inspect exact fields before using them."
    if order_fields:
        return "Exit-related fields were found in order history, but this does not prove a currently active TP/SL is attached to an open position."
    if order_history.get("hidden"):
        return "Order history is hidden; TP/SL availability cannot be determined."
    if order_history.get("available") is False:
        return "Kopyon does not list order history for this source; TP/SL availability remains unknown."
    return "No explicit TP/SL fields were exposed in the sampled open positions or order-history rows."


def audit_source(client, source, config, sample_size=DEFAULT_SAMPLE_SIZE, observed_at=None):
    leaderboard = _safe_call(client, source, "traders", config["leaderboard"])
    source_result = {
        "source": source,
        "label": config["label"],
        "leaderboard": leaderboard,
        "traders": [],
    }
    if not leaderboard["ok"]:
        source_result["status"] = "LEADERBOARD_FAILED"
        source_result["error"] = leaderboard["error"]
        return source_result

    leaderboard_data = leaderboard["data"]
    rows = list(leaderboard_data.get("traders") or [])
    source_result["leaderboard_total"] = leaderboard_data.get("total")
    source_result["leaderboard_has_more"] = bool(leaderboard_data.get("hasMore"))
    source_result["leaderboard_pagination_errors"] = []
    page = int(config["leaderboard"].get("page", 1))
    while len(rows) < sample_size and leaderboard_data.get("hasMore"):
        page += 1
        page_params = dict(config["leaderboard"])
        page_params["page"] = page
        next_page = _safe_call(client, source, "traders", page_params)
        if not next_page["ok"]:
            source_result["leaderboard_pagination_errors"].append(next_page["error"])
            break
        leaderboard_data = next_page["data"]
        next_rows = leaderboard_data.get("traders") or []
        if not next_rows:
            break
        rows.extend(next_rows)
    source_result["leaderboard_rows_received"] = len(rows)
    worker_count = int(os.getenv("KOPYON_AUDIT_WORKERS", str(DEFAULT_AUDIT_WORKERS)))
    if worker_count < 1 or worker_count > 8:
        raise ValueError("KOPYON_AUDIT_WORKERS must be between 1 and 8.")
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        source_result["traders"] = list(executor.map(
            lambda trader: audit_trader(client, source, trader, config, observed_at=observed_at),
            rows[:sample_size],
        ))
    source_result["budget_exhausted"] = bool(getattr(client, "budget_exhausted", False))
    source_result["status"] = "PARTIAL_BUDGET" if source_result["budget_exhausted"] else "OK"
    source_result["summary"] = summarize_source(source_result)
    return source_result


def summarize_source(source_result):
    traders = source_result.get("traders", [])
    open_positions = [
        position
        for trader in traders
        for position in trader.get("open_positions", [])
    ]
    hidden_traders = sum(1 for trader in traders if trader.get("positions_hidden"))
    tp_sl_open = sum(
        trader.get("tp_sl_audit", {}).get("open_positions_with_explicit_exit_fields", 0)
        for trader in traders
    )
    tp_sl_orders = sum(
        trader.get("tp_sl_audit", {}).get("order_history_rows_with_exit_related_fields", 0)
        for trader in traders
    )
    history_rows = sum(
        trader.get("position_history", {}).get("rows_fetched", 0)
        for trader in traders
    )
    tier_a_traders = sum(
        1 for trader in traders
        if trader.get("copy_quality_assessment", {}).get("tier") == "A"
    )
    tier_b_traders = sum(
        1 for trader in traders
        if trader.get("copy_quality_assessment", {}).get("tier") == "B"
    )
    entry_ready_traders = sum(
        1 for trader in traders
        if trader.get("copy_quality_assessment", {}).get("entry_ready")
    )
    return {
        "sampled_traders": len(traders),
        "visible_open_positions": len(open_positions),
        "traders_with_hidden_positions": hidden_traders,
        "closed_history_rows": history_rows,
        "open_positions_with_tp_sl_fields": tp_sl_open,
        "order_rows_with_exit_related_fields": tp_sl_orders,
        "tier_a_traders": tier_a_traders,
        "tier_b_watchlist_traders": tier_b_traders,
        "quality_qualified_traders": tier_a_traders + tier_b_traders,
        "entry_ready_traders": entry_ready_traders,
    }



def _candidate_quality_score(candidate):
    """Rank candidates by proven quality and compatibility with the copy policy."""
    tier_score = 100.0 if candidate.get("tier") == "A" else 50.0
    win_rate = _as_number(candidate.get("win_rate")) or 0.0
    profit_factor = _as_number(candidate.get("profit_factor")) or 0.0
    drawdown = _as_number(candidate.get("max_drawdown"))
    average_leverage = _as_number(candidate.get("average_historical_leverage"))
    sample_size = _as_number(candidate.get("sample_size")) or 0.0
    leverage_compatibility = _as_number(candidate.get("at_or_below_10x_ratio"))
    if leverage_compatibility is None:
        leverage_compatibility = 0.0
    drawdown_score = max(0.0, 1.0 - drawdown) if drawdown is not None else 0.5
    leverage_score = max(0.0, 1.0 - (average_leverage or 10.0) / 10.0)
    entry_score = 10.0 if candidate.get("entry_ready") else 0.0
    return round(
        tier_score
        + min(sample_size, 20.0) * 0.5
        + win_rate * 20.0
        + min(profit_factor, 3.0) * 5.0
        + drawdown_score * 5.0
        + leverage_compatibility * 10.0
        + leverage_score * 5.0
        + entry_score,
        4,
    )


def build_quality_watchlist(report, limit=10):
    """Export at most ten best A/B traders; Tier B remains watchlist-only."""
    if isinstance(limit, bool) or int(limit) < 1 or int(limit) > 10:
        raise ValueError("watchlist limit must be between 1 and 10")
    candidates = []
    for source_result in report.get("sources", []):
        for trader in source_result.get("traders", []):
            deep_validation = trader.get("deep_validation") or {}
            assessment = (
                deep_validation.get("reassessed_assessment")
                if deep_validation.get("reassessed_assessment") is not None
                else trader.get("copy_quality_assessment")
            ) or {}
            tier = assessment.get("tier")
            if tier not in {"A", "B"}:
                continue
            entry_ready = tier == "A" and bool(assessment.get("entry_ready"))
            candidate = {
                "candidate_id": f"{source_result.get('source')}:{trader.get('trader_id')}",
                "source": source_result.get("source"),
                "source_label": source_result.get("label"),
                "trader_id": trader.get("trader_id"),
                "name": trader.get("name"),
                "tier": tier,
                "watchlist_status": (
                    "ENTRY_READY" if entry_ready
                    else "QUALIFIED_WAITING_FOR_POSITION" if tier == "A"
                    else "WATCHLIST_ONLY"
                ),
                "sample_size": assessment.get("sample_size"),
                "win_rate": assessment.get("win_rate"),
                "pnl": assessment.get("pnl"),
                "pnl_currency": assessment.get("pnl_currency"),
                "pnl_basis": assessment.get("pnl_basis"),
                "profit_factor": assessment.get("profit_factor"),
                "high_leverage_ratio": assessment.get("high_leverage_ratio"),
                "average_historical_leverage": assessment.get("average_historical_leverage"),
                "at_or_below_10x_ratio": assessment.get("at_or_below_10x_ratio"),
                "leverage_data_complete": assessment.get("leverage_data_complete"),
                "max_drawdown": assessment.get("max_drawdown"),
                "portfolio_visible": assessment.get("portfolio_visible"),
                "profile_visibility": trader.get("profile_visibility"),
                "entry_ready": entry_ready,
                "entry_ready_positions": (
                    assessment.get("entry_ready_positions") or [] if entry_ready else []
                ),
                "open_position_alerts": assessment.get("open_position_alerts") or [],
                "entry_policy": assessment.get("entry_policy") or {},
                "quality_rejection_reasons": assessment.get("quality_rejection_reasons") or [],
                "entry_rejection_reasons": assessment.get("entry_rejection_reasons") or [],
            }
            candidate["selection_score"] = _candidate_quality_score(candidate)
            candidates.append(candidate)
    candidates.sort(key=lambda item: (
        0 if item["tier"] == "A" else 1,
        -item["selection_score"],
        item["source"] or "",
        item["trader_id"] or "",
    ))
    selected = candidates[:int(limit)]
    for rank, candidate in enumerate(selected, start=1):
        candidate["rank"] = rank
    return {
        "version": 2,
        "generated_at": report.get("generated_at"),
        "source_count": report.get("source_count", len(report.get("sources", []))),
        "sample_size_per_source": report.get("sample_size"),
        "api_request_count": report.get("api_request_count"),
        "api_request_limit": report.get("api_request_limit"),
        "api_budget_exhausted": report.get("api_budget_exhausted", False),
        "selection_policy": {
            "maximum_traders": int(limit),
            "tier_a_first": True,
            "tier_b_watchlist_only": True,
            "maximum_entry_leverage": 10,
            "maximum_positive_roi_percent_exclusive": 20,
            "position_age_limit_minutes": None,
            "ranking_factors": [
                "quality_tier", "win_rate", "profit_factor", "drawdown",
                "historical_leverage_compatibility", "sample_size", "current_entry_readiness",
            ],
        },
        "summary": {
            "tier_a": sum(1 for item in selected if item["tier"] == "A"),
            "tier_b_watchlist_only": sum(1 for item in selected if item["tier"] == "B"),
            "entry_ready": sum(1 for item in selected if item["entry_ready"]),
            "candidate_count": len(selected),
            "qualified_candidates_before_limit": len(candidates),
            "selected_limit": int(limit),
        },
        "safety": {
            "read_only": True,
            "tier_b_can_open_paper_trade": False,
            "tier_c_included": False,
            "paper_trading_state_modified": False,
            "real_exchange_orders_placed": False,
        },
        "candidates": selected,
    }


def build_markdown_report(report):
    lines = [
        "# Kopyon Multi-Source Data Audit",
        "",
        f"- Generated at: {report['generated_at']}",
        f"- Sample size per source: {report['sample_size']}",
        f"- API requests attempted: {report['api_request_count']}",
        f"- Per-run API request cap: {report.get('api_request_limit', 'not configured')}",
        f"- API request budget exhausted: {report.get('api_budget_exhausted', False)}",
        "- Mode: read-only diagnostic; no Paper Trading state changes and no exchange orders.",
        "",
        "| Source | Status | Traders sampled | Visible open positions | Hidden portfolios | Closed-history rows | Tier A | Tier B watchlist | Entry-ready now | Open positions with TP/SL fields | Order rows with exit-related fields |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for source in report["sources"]:
        summary = source.get("summary", {})
        lines.append(
            f"| {source['label']} | {source['status']} | "
            f"{summary.get('sampled_traders', 0)} | "
            f"{summary.get('visible_open_positions', 0)} | "
            f"{summary.get('traders_with_hidden_positions', 0)} | "
            f"{summary.get('closed_history_rows', 0)} | "
            f"{summary.get('tier_a_traders', 0)} | "
            f"{summary.get('tier_b_watchlist_traders', 0)} | "
            f"{summary.get('entry_ready_traders', 0)} | "
            f"{summary.get('open_positions_with_tp_sl_fields', 0)} | "
            f"{summary.get('order_rows_with_exit_related_fields', 0)} |"
        )
    lines.extend(["", "## Copy-quality screening (read-only)", ""])
    lines.append("Tier A meets the stronger evidence thresholds and may proceed to fresh-position checks. Tier B is watchlist-only. Tier C fails minimum quality. A new Paper Trade still requires a visible portfolio and a fresh, supported crypto position within leverage and ROI limits.")
    lines.append("")
    for source_result in report["sources"]:
        for trader in source_result.get("traders", []):
            assessment = trader.get("copy_quality_assessment") or {}
            if assessment.get("tier") in {"A", "B"}:
                win_rate_text = (
                    f"{assessment.get('win_rate'):.1%}"
                    if assessment.get('win_rate') is not None else "n/a"
                )
                pnl_value = assessment.get("pnl")
                pnl_text = f"{pnl_value:.4f}" if pnl_value is not None else "n/a"
                lines.append(
                    f"- **[{assessment.get('tier')}] {trader.get('name') or trader.get('trader_id')}** "
                    f"({source_result['label']}): "
                    f"{assessment.get('sample_size', 0)} valid trades, "
                    f"win rate={win_rate_text}, "
                    f"PnL={pnl_text} {assessment.get('pnl_currency') or 'unknown'} ({assessment.get('pnl_basis')}), "
                    f"PF={assessment.get('profit_factor')}, "
                    f">10x={assessment.get('high_leverage_count')}, "
                    f"portfolio_visible={assessment.get('portfolio_visible')}, "
                    f"entry_ready={assessment.get('entry_ready')}"
                )
                if assessment.get("quality_rejection_reasons"):
                    lines.append("  - Quality rejections: " + ", ".join(assessment["quality_rejection_reasons"]))
                if assessment.get("entry_rejection_reasons"):
                    lines.append("  - Entry rejections: " + ", ".join(assessment["entry_rejection_reasons"]))
    lines.extend(["", "## Tier A deep validation", ""])
    lines.append("Deep validation uses paginated closed-trade history. Realized drawdown is reported in PnL currency (not percent) and excludes unrealized exposure.")
    for source_result in report["sources"]:
        for trader in source_result.get("traders", []):
            deep = trader.get("deep_validation")
            if not deep:
                continue
            metrics = deep.get("metrics", {})
            win_rate_value = metrics.get("win_rate")
            win_rate_text = f"{win_rate_value:.1%}" if win_rate_value is not None else "n/a"
            lines.append(
                f"- **{trader.get('name') or trader.get('trader_id')}** ({source_result['label']}): "
                f"{metrics.get('valid_closed_trades', 0)}/{deep.get('requested_trades')} valid trades, "
                f"WR={win_rate_text}, PF={metrics.get('profit_factor')}, "
                f"PnL={metrics.get('pnl')} {metrics.get('pnl_basis')}, "
                f"avg win={metrics.get('average_win')}, avg loss={metrics.get('average_loss')}, "
                f"realized DD={metrics.get('realized_peak_to_trough_drawdown')}, "
                f"max loss streak={metrics.get('max_consecutive_losses')}, "
                f"reassessed tier={deep.get('reassessed_tier')}, complete={deep.get('complete')}"
            )
            if deep.get("fetch_error"):
                lines.append("  - Deep-history fetch error: " + deep["fetch_error"])
    lines.extend(["", "## Trader-level TP/SL findings", ""])
    for source in report["sources"]:
        lines.append(f"### {source['label']}")
        if not source.get("traders"):
            lines.append(f"- No trader samples. {source.get('error', '')}")
            lines.append("")
            continue
        for trader in source["traders"]:
            lines.append(
                f"- **{trader.get('name') or trader.get('trader_id')}** "
                f"({trader.get('trader_id')}): {trader.get('tp_sl_audit', {}).get('interpretation', 'Not assessed')}"
            )
            profile_visibility = trader.get("profile_visibility") or {}
            lines.append(
                "  - Profile visibility: "
                f"kind={profile_visibility.get('kind')}, "
                f"positionsHidden={profile_visibility.get('positions_hidden')}, "
                f"daysActive={profile_visibility.get('days_active')}"
            )
            for position in trader.get("open_positions", []):
                lines.append(
                    f"  - {position.get('symbol')} {position.get('side')}: "
                    f"ROI={position.get('roi_percent')}%, leverage={position.get('leverage')}x, "
                    f"exit fields={json.dumps(position.get('exit_fields', {}), ensure_ascii=False)}"
                )
        lines.append("")
    lines.extend([
        "## Interpretation notes",
        "",
        "- ROI is reported by Kopyon as a fraction in normalized position data; this report also displays it as percent (fraction × 100).",
        "- A missing field is not treated as zero and an empty visible list is not treated as a closed position when the source marks data hidden.",
        "- Executed order history is not proof of an active TP/SL order. Any trigger-related field must be matched to the correct open position before it can be used.",
        "- This audit does not alter the existing Binance monitor or Paper Trading records.",
    ])
    return "\n".join(lines) + "\n"


def run_audit(
    api_key, sample_size=DEFAULT_SAMPLE_SIZE, output_dir=OUTPUT_DIR,
    client=None, max_requests=DEFAULT_MAX_API_REQUESTS,
    deep_history_rows=DEFAULT_DEEP_HISTORY_ROWS,
):
    if not api_key:
        raise ValueError("KOPYON_API_KEY is required. Add it as a GitHub Actions secret.")
    if sample_size < 1 or sample_size > 50:
        raise ValueError("sample_size must be between 1 and 50.")

    api_client = client or KopyonAuditClient(api_key, max_requests=max_requests)
    observed_at = datetime.now(timezone.utc)
    sources = []
    for source, config in SOURCE_CONFIGS.items():
        if getattr(api_client, "budget_exhausted", False):
            sources.append({
                "source": source,
                "label": config["label"],
                "status": "SKIPPED_BUDGET",
                "error": "Per-run Kopyon API request budget was exhausted before this source started.",
                "traders": [],
            })
            continue
        sources.append(audit_source(
            api_client, source, config, sample_size, observed_at=observed_at
        ))
    deep_validate_tier_a_candidates(api_client, sources, max_trades=deep_history_rows, observed_at=observed_at)
    report = {
        "version": 2,
        "generated_at": observed_at.isoformat(),
        "sample_size": sample_size,
        "api_request_count": api_client.request_count,
        "api_request_limit": getattr(api_client, "max_requests", None),
        "api_budget_exhausted": bool(getattr(api_client, "budget_exhausted", False)),
        "source_count": len(sources),
        "sources": sources,
        "safety": {
            "read_only": True,
            "paper_trading_state_modified": False,
            "real_exchange_orders_placed": False,
        },
    }

    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    json_path = output_path / "kopyon_multi_source_audit.json"
    markdown_path = output_path / "kopyon_multi_source_audit.md"
    watchlist_path = output_path / "kopyon_quality_watchlist.json"
    watchlist = build_quality_watchlist(report)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    markdown_path.write_text(build_markdown_report(report), encoding="utf-8")
    watchlist_path.write_text(json.dumps(watchlist, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Audit complete. Sources: {len(sources)}. API requests attempted: {api_client.request_count}.")
    print(f"JSON report: {json_path}")
    print(f"Markdown report: {markdown_path}")
    print(f"Quality watchlist: {watchlist_path}")
    return report


def main():
    api_key = os.getenv("KOPYON_API_KEY")
    sample_size = int(os.getenv("KOPYON_AUDIT_SAMPLE_SIZE", str(DEFAULT_SAMPLE_SIZE)))
    max_requests = int(os.getenv("KOPYON_AUDIT_MAX_REQUESTS", str(DEFAULT_MAX_API_REQUESTS)))
    deep_history_rows = int(os.getenv("KOPYON_AUDIT_DEEP_HISTORY_ROWS", str(DEFAULT_DEEP_HISTORY_ROWS)))
    run_audit(api_key, sample_size=sample_size, max_requests=max_requests, deep_history_rows=deep_history_rows)


if __name__ == "__main__":
    main()
