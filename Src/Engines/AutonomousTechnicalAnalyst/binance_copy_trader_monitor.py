"""Monitor public Binance Futures Copy Trading portfolios through Kopyon.

This module observes public position snapshots only. It never places orders.
The free-plan mode polls one selected trader every 20 minutes in rotation.
Leaderboard selection is refreshed hourly. API calls are budgeted across
this monitor and the separate Kopyon watcher workflow.
"""

import hashlib
import json
import os
import statistics
from pathlib import Path
from datetime import datetime, timedelta, timezone
import time

import requests

API_BASE = "https://api.kopyon.com/v5/binance-copy-trading"
STATE_PATH = Path("Data/Signals/binance_copy_trader_state.json")
ANALYTICS_PATH = Path("Data/Signals/binance_copy_trader_analytics.json")
PERFORMANCE_PERIODS = ("7D", "30D", "90D")
PERFORMANCE_REFRESH_DAYS = 3
RANKING_REFRESH_SECONDS = 3600
TOP_N = 10
RANKING_ROWS = 20
HISTORY_BACKFILL_TRADERS_PER_DAY = 5
CANDIDATE_RESEARCH_PER_DAY = 1
CANDIDATE_RESEARCH_PAGE_SIZE = 20
CANDIDATE_RESEARCH_HIDDEN_RETRY_DAYS = 7
CANDIDATE_RESEARCH_EXHAUSTED_RETRY_DAYS = 30
REQUEST_TIMEOUT = 30
HEARTBEAT_INTERVAL_SECONDS = 3600
MAX_COPY_LEVERAGE = 20.0
MAX_COPY_ENTRY_AGE_SECONDS = 15 * 60
TRADER_LEVERAGE_SAMPLE_SIZE = 20
TRADER_HIGH_LEVERAGE_MAX_RATIO = 0.30
TRADER_MIN_COPY_WIN_RATE = 0.60
TRADER_MIN_COPY_PROFIT_FACTOR = 1.20
TRADER_MAX_DRAWDOWN = 0.25
MAX_HIGH_LEVERAGE_MARGIN_USDT = 10.0
PAPER_TEST_DAYS = 7
PAPER_MARGIN_USDT = 100.0
PAPER_STARTING_BALANCE_USDT = 10000.0
PAPER_FEE_RATE = 0.0005
PAPER_SLIPPAGE_RATE = 0.0002
PAPER_CLOSE_HISTORY_CALLS_PER_DAY = 30
BINANCE_FUTURES_MARK_PRICE_URL = "https://fapi.binance.com/fapi/v1/premiumIndex"




class KopyonClient:
    def __init__(self, api_key, session=None):
        self.api_key = api_key
        self.session = session or requests.Session()

    def get(self, endpoint, params=None):
        url = f"{API_BASE}/{endpoint}"
        request_params = params or {}
        retryable_statuses = {429, 500, 502, 503, 504}
        max_attempts = 3

        for attempt in range(max_attempts):
            try:
                response = self.session.get(
                    url,
                    headers={"X-API-KEY": self.api_key},
                    params=request_params,
                    timeout=REQUEST_TIMEOUT,
                )
                status_code = getattr(response, "status_code", None)
                if status_code == 429:
                    print(
                        f"WARNING: Kopyon returned HTTP 429 for {endpoint}; "
                        "request stopped without retry to protect the shared account quota."
                    )
                    response.raise_for_status()

                if status_code in retryable_statuses and attempt < max_attempts - 1:
                    retry_after = getattr(response, "headers", {}).get("Retry-After")
                    try:
                        delay = min(max(float(retry_after), 1.0), 15.0)
                    except (TypeError, ValueError):
                        delay = 2 ** (attempt + 1)
                    print(
                        f"WARNING: Kopyon returned HTTP {status_code} for {endpoint}; "
                        f"retrying in {delay:g}s ({attempt + 1}/{max_attempts - 1})."
                    )
                    time.sleep(delay)
                    continue

                response.raise_for_status()
                payload = response.json()
                if payload.get("error"):
                    raise RuntimeError(f"Kopyon API error: {payload['error']}")
                return payload.get("data") or {}

            except requests.exceptions.RequestException as error:
                if getattr(response, "status_code", None) == 429:
                    raise
                if attempt >= max_attempts - 1:
                    raise
                delay = 2 ** (attempt + 1)
                print(
                    f"WARNING: Kopyon request failed for {endpoint} "
                    f"({type(error).__name__}); retrying in {delay}s "
                    f"({attempt + 1}/{max_attempts - 1})."
                )
                time.sleep(delay)

        raise RuntimeError(f"Kopyon request failed after {max_attempts} attempts: {endpoint}")

    def get_ranked_traders(self, period):
        data = self.get(
            "traders",
            {"period": period, "sortBy": "sharpeRatio", "order": "DESC",
             "page": 1, "rows": RANKING_ROWS},
        )
        return data.get("traders") or []

    def get_open_positions(self, trader_id):
        return self.get("openPositions", {"traderId": trader_id})

    def get_trader_profile(self, trader_id):
        return self.get("traderProfile", {"traderId": trader_id})

    def get_position_history(self, trader_id, rows=20, sort_by="closed", cursor=None):
        params = {"traderId": trader_id, "rows": rows, "sortBy": sort_by}
        if cursor:
            params["cursor"] = cursor
        return self.get("positionHistory", params)

    def get_performance(self, trader_id, period):
        if period not in PERFORMANCE_PERIODS:
            raise ValueError(f"Unsupported performance period: {period}")
        data = self.get("performance", {"traderId": trader_id, "period": period})
        if not isinstance(data, dict) or data.get("period") != period:
            raise ValueError(
                f"Kopyon performance response period mismatch for {trader_id}: "
                f"expected {period}, received {data.get('period') if isinstance(data, dict) else 'invalid response'}"
            )
        return data


def _number(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def trader_leverage_profile(history_trades, sample_size=TRADER_LEVERAGE_SAMPLE_SIZE):
    """Assess recent closed positions against the 20x copy limit and 30% tolerance."""
    closed = [
        trade for trade in (history_trades or [])
        if str(trade.get("status") or "").upper() == "CLOSED"
        and _number(trade.get("leverage"), None) is not None
        and _number(trade.get("leverage"), 0) > 0
    ]
    closed.sort(key=lambda trade: _number(trade.get("closedAt"), 0), reverse=True)
    sample = closed[:sample_size]
    high_count = sum(1 for trade in sample if _number(trade.get("leverage"), 0) > MAX_COPY_LEVERAGE)
    ratio = high_count / len(sample) if sample else None
    return {
        "sample_size": len(sample),
        "required_sample_size": sample_size,
        "high_leverage_count": high_count,
        "high_leverage_ratio": ratio,
        "max_copy_leverage": MAX_COPY_LEVERAGE,
        "qualified": len(sample) >= sample_size and ratio <= TRADER_HIGH_LEVERAGE_MAX_RATIO,
        "reason": (
            "insufficient_leverage_history" if len(sample) < sample_size
            else "high_leverage_ratio_above_limit" if ratio > TRADER_HIGH_LEVERAGE_MAX_RATIO
            else None
        ),
    }


def trader_copy_quality_profile(history_trades, sample_size=TRADER_LEVERAGE_SAMPLE_SIZE):
    """Evaluate recent closed USDT trades before a trader can generate copy signals."""
    closed = [
        trade for trade in (history_trades or [])
        if str(trade.get("status") or "").upper() == "CLOSED"
        and str(trade.get("pnlCurrency") or "").upper() == "USDT"
        and _number(trade.get("leverage"), None) is not None
        and 0 < _number(trade.get("leverage"), 0)
        and (trade.get("netPnl") is not None or trade.get("grossPnl") is not None)
    ]
    closed.sort(key=lambda trade: _number(trade.get("closedAt"), 0), reverse=True)
    sample = closed[:sample_size]
    pnl_field = (
        "netPnl" if sample and all(trade.get("netPnl") is not None for trade in sample)
        else "grossPnl"
    )
    pnls = [_number(trade.get(pnl_field), 0.0) for trade in sample]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    win_rate = len(wins) / len(pnls) if pnls else None
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else None
    leverage_profile = trader_leverage_profile(sample, sample_size=sample_size)

    reason = None
    if len(sample) < sample_size:
        reason = "insufficient_closed_usdt_history"
    elif not leverage_profile["qualified"]:
        reason = "high_leverage_ratio_above_limit"
    elif win_rate is None or win_rate < TRADER_MIN_COPY_WIN_RATE:
        reason = "win_rate_below_copy_minimum"
    elif sum(pnls) <= 0:
        reason = "nonpositive_recent_pnl"
    elif gross_loss > 0 and profit_factor < TRADER_MIN_COPY_PROFIT_FACTOR:
        reason = "profit_factor_below_copy_minimum"

    return {
        "qualified": reason is None,
        "reason": reason,
        "sample_size": len(sample),
        "required_sample_size": sample_size,
        "win_rate": win_rate,
        "pnl": sum(pnls) if pnls else None,
        "profit_factor": profit_factor,
        "pnl_basis": "net" if pnl_field == "netPnl" else "gross_before_fees",
        "high_leverage_count": leverage_profile["high_leverage_count"],
        "high_leverage_ratio": leverage_profile["high_leverage_ratio"],
        "max_copy_leverage": MAX_COPY_LEVERAGE,
    }



def copy_quality_is_current_and_verified(trader, history_trades, history_fetched_at, observed_at):
    """Require a same-day, successful 20-trade quality sample before copying new entries."""
    if not isinstance(trader.get("copy_quality"), dict):
        return False
    if not history_fetched_at:
        return False
    try:
        fetched_at = datetime.fromisoformat(history_fetched_at)
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    if fetched_at.astimezone(timezone.utc).date() != observed_at.astimezone(timezone.utc).date():
        return False
    return trader_copy_quality_profile(history_trades).get("qualified", False)


def select_top_traders(rankings_30d, rankings_90d, limit=TOP_N, return_diagnostics=False, history_trades_by_trader=None, profile_by_trader=None):
    """Blend leaderboard ranks and preserve an audit trail without changing eligibility rules."""
    candidates = {}
    missing_trader_id = 0

    for period, period_weight, traders in (
        ("30D", 0.60, rankings_30d),
        ("90D", 0.40, rankings_90d),
    ):
        for rank, trader in enumerate(traders, start=1):
            trader_id = str(trader.get("traderId") or "").strip()
            if not trader_id:
                missing_trader_id += 1
                continue
            item = candidates.setdefault(
                trader_id,
                {"trader": trader, "weighted_rank": 0.0, "weight_seen": 0.0,
                 "rankings": {}},
            )
            item["weighted_rank"] += rank * period_weight
            item["weight_seen"] += period_weight
            item["rankings"][period] = {
                "rank": rank,
                "pnl": trader.get("pnl"),
                "roi": trader.get("roi"),
                "copier_pnl": trader.get("copierPnl"),
                "sharpe_ratio": trader.get("sharpeRatio"),
                "win_rate": trader.get("winRate"),
                "max_drawdown": trader.get("maxDrawdown"),
                "trades": trader.get("trades"),
                "wins": trader.get("wins"),
                "losses": trader.get("losses"),
            }
            if _number(trader.get("maxDrawdown"), 0.0) > _number(
                item["trader"].get("maxDrawdown"), 0.0
            ):
                item["trader"] = trader

    diagnostics = {
        "ranking_rows_30d": len(rankings_30d),
        "ranking_rows_90d": len(rankings_90d),
        "missing_trader_id_rows": missing_trader_id,
        "unique_candidates": len(candidates),
        "rejected_nonpositive_sharpe": 0,
        "rejected_drawdown_over_limit": 0,
        "rejected_nonpositive_copier_pnl": 0,
        "rejected_low_win_rate": 0,
        "rejected_insufficient_leverage_history": 0,
        "rejected_high_leverage_ratio": 0,
        "rejected_low_copy_quality": 0,
        "rejected_noncopyable_portfolio": 0,
    }
    eligible = []
    audit_rows = []

    for trader_id, item in candidates.items():
        trader = item["trader"]
        sharpe = _number(trader.get("sharpeRatio"), 0.0)
        drawdown = _number(trader.get("maxDrawdown"), 0.0)
        copier_pnl = trader.get("copierPnl")
        win_rate = trader.get("winRate")
        profile = (profile_by_trader or {}).get(trader_id)
        copy_quality = None
        rejection_reason = None

        if sharpe <= 0:
            diagnostics["rejected_nonpositive_sharpe"] += 1
            rejection_reason = "nonpositive_sharpe"
        elif drawdown > TRADER_MAX_DRAWDOWN:
            diagnostics["rejected_drawdown_over_limit"] += 1
            rejection_reason = "drawdown_over_limit"
        elif win_rate is not None and _number(win_rate, 0.0) < TRADER_MIN_COPY_WIN_RATE:
            diagnostics["rejected_low_win_rate"] += 1
            rejection_reason = "low_win_rate"
        elif copier_pnl is not None and _number(copier_pnl) <= 0:
            diagnostics["rejected_nonpositive_copier_pnl"] += 1
            rejection_reason = "nonpositive_copier_pnl"
        elif isinstance(profile, dict) and profile.get("profile_status") == "ok":
            shared = profile.get("positions_shared")
            shared_is_false = shared is False or str(shared).strip().lower() in {"false", "0", "no"}
            portfolio_status = str(profile.get("portfolio_status") or "").upper()
            if shared_is_false or (portfolio_status and portfolio_status != "ACTIVE"):
                diagnostics["rejected_noncopyable_portfolio"] += 1
                rejection_reason = "noncopyable_portfolio"

        if rejection_reason is None and history_trades_by_trader is not None:
            history = history_trades_by_trader.get(trader_id, {})
            copy_quality = trader_copy_quality_profile(
                history.values() if isinstance(history, dict) else history
            )
            if not copy_quality["qualified"]:
                if copy_quality["reason"] == "insufficient_closed_usdt_history":
                    diagnostics["rejected_insufficient_leverage_history"] += 1
                elif copy_quality["reason"] == "high_leverage_ratio_above_limit":
                    diagnostics["rejected_high_leverage_ratio"] += 1
                else:
                    diagnostics["rejected_low_copy_quality"] += 1
                rejection_reason = copy_quality["reason"]

        average_rank = item["weighted_rank"] / max(item["weight_seen"], 0.01)
        audit_rows.append({
            "trader_id": trader_id,
            "name": trader.get("name") or f"Trader {trader_id[-6:]}",
            "weighted_rank": average_rank,
            "ranking_30d": item["rankings"].get("30D"),
            "ranking_90d": item["rankings"].get("90D"),
            "sharpe_ratio": trader.get("sharpeRatio"),
            "max_drawdown": trader.get("maxDrawdown"),
            "win_rate": trader.get("winRate"),
            "pnl": trader.get("pnl"),
            "copier_pnl": trader.get("copierPnl"),
            "decision": "REJECTED" if rejection_reason else "ELIGIBLE",
            "rejection_reason": rejection_reason,
            "copy_quality": copy_quality,
            "profile_status": profile.get("profile_status") if isinstance(profile, dict) else "not_checked",
            "positions_shared": profile.get("positions_shared") if isinstance(profile, dict) else None,
            "portfolio_status": profile.get("portfolio_status") if isinstance(profile, dict) else None,
        })
        if rejection_reason is None:
            eligible.append((average_rank, trader_id, trader, copy_quality))

    diagnostics["eligible_candidates"] = len(eligible)
    eligible.sort(key=lambda row: (row[0], -_number(row[2].get("sharpeRatio"))))
    selected = []
    selected_ids = set()
    for rank, (_, trader_id, trader, copy_quality) in enumerate(eligible[:limit], start=1):
        selected_ids.add(trader_id)
        selected.append({
            "rank": rank,
            "trader_id": trader_id,
            "name": trader.get("name") or f"Trader {trader_id[-6:]}",
            "sharpe_ratio": trader.get("sharpeRatio"),
            "max_drawdown": trader.get("maxDrawdown"),
            "win_rate": trader.get("winRate"),
            "copier_pnl": trader.get("copierPnl"),
            "roi": trader.get("roi"),
            "pnl": trader.get("pnl"),
            "copy_quality": copy_quality,
        })

    for row in audit_rows:
        if row["decision"] == "ELIGIBLE":
            row["decision"] = "SELECTED" if row["trader_id"] in selected_ids else "ELIGIBLE_NOT_SELECTED"
            if row["trader_id"] in selected_ids:
                row["selection_rank"] = next(
                    item["rank"] for item in selected if item["trader_id"] == row["trader_id"]
                )
    audit_rows.sort(key=lambda row: (
        row.get("weighted_rank") if row.get("weighted_rank") is not None else float("inf"),
        row.get("name") or "",
    ))
    diagnostics["candidate_audit"] = audit_rows
    if return_diagnostics:
        return selected, diagnostics
    return selected

def historical_median_margin(history_trades):
    """Return a trader's median historical margin when at least five samples exist."""
    margins = []
    for trade in history_trades or []:
        leverage = _number(trade.get("leverage"), None)
        currency = str(trade.get("pnlCurrency") or "").upper()
        if leverage is None or leverage <= 0 or currency not in {"USD", "USDT", "USDC", "BUSD"}:
            continue
        volume = _number(trade.get("maxOpenInterest"), None)
        if volume is None or volume <= 0:
            volume = _number(trade.get("openedVolume"), None)
        entry_price = _number(trade.get("entryPrice"), None)
        if volume is None or volume <= 0 or entry_price is None or entry_price <= 0:
            continue
        margin = abs(volume * entry_price) / leverage
        if margin > 0:
            margins.append(margin)
    if len(margins) < 5:
        return None
    return statistics.median(margins)


def position_quality_rejection(position, reference_median_margin=None, observed_at=None):
    """Reject positions that cannot be copied promptly with a verifiable open time."""
    leverage = _number(position.get("leverage"), None)
    if leverage is None or leverage <= 0:
        return {"reason": "missing_or_invalid_leverage", "leverage": leverage,
                "max_copy_leverage": MAX_COPY_LEVERAGE}
    if leverage > MAX_COPY_LEVERAGE:
        return {"reason": "leverage_above_copy_limit", "leverage": leverage,
                "max_copy_leverage": MAX_COPY_LEVERAGE}

    opened_at = _timestamp_from_milliseconds(position.get("openedAt"))
    if opened_at is None:
        return {"reason": "missing_or_invalid_source_open_time"}
    observed = observed_at or datetime.now(timezone.utc)
    age_seconds = (observed - opened_at).total_seconds()
    if age_seconds < -60:
        return {"reason": "source_open_time_in_future", "age_seconds": age_seconds}
    if age_seconds > MAX_COPY_ENTRY_AGE_SECONDS:
        return {
            "reason": "source_position_too_old",
            "age_seconds": age_seconds,
            "max_entry_age_seconds": MAX_COPY_ENTRY_AGE_SECONDS,
        }
    return None


def filter_position_quality(positions, reference_median_margin=None, observed_at=None):
    """Separate eligible positions from suspicious positions kept for audit."""
    eligible = []
    excluded = []
    for position in positions or []:
        rejection = position_quality_rejection(
            position, reference_median_margin=reference_median_margin,
            observed_at=observed_at,
        )
        if rejection is None:
            eligible.append(position)
        else:
            excluded.append({
                "position": position,
                "filter": rejection,
            })
    return eligible, excluded


def initialize_paper_trading(now):
    started_at = now.isoformat()
    ends_at = (now + timedelta(days=PAPER_TEST_DAYS)).isoformat()
    return {
        "version": 1,
        "status": "RUNNING",
        "started_at": started_at,
        "ends_at": ends_at,
        "starting_balance_usdt": PAPER_STARTING_BALANCE_USDT,
        "margin_per_trade_usdt": PAPER_MARGIN_USDT,
        "fee_rate_per_side": PAPER_FEE_RATE,
        "slippage_rate_per_side": PAPER_SLIPPAGE_RATE,
        "trades": {},
        "rejected_entries": [],
        "close_history_calls_date": now.date().isoformat(),
        "close_history_calls": 0,
        "equity_peak_usdt": PAPER_STARTING_BALANCE_USDT,
        "max_drawdown_usdt": 0.0,
        "max_drawdown_pct": 0.0,
        "equity_snapshots": [],
    }


def _paper_trade_key(trader_id, position):
    return f"{trader_id}:{_position_key(position)}"


def _timestamp_from_milliseconds(value):
    timestamp = _number(value, None)
    if timestamp is None or timestamp <= 0:
        return None
    try:
        return datetime.fromtimestamp(timestamp / 1000.0, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _paper_fill_price(reference_price, side, is_entry):
    price = _number(reference_price, None)
    if price is None or price <= 0:
        return None
    direction = str(side).upper()
    if is_entry:
        return price * (1 + PAPER_SLIPPAGE_RATE if direction == "LONG" else 1 - PAPER_SLIPPAGE_RATE)
    return price * (1 - PAPER_SLIPPAGE_RATE if direction == "LONG" else 1 + PAPER_SLIPPAGE_RATE)


def create_paper_trade(trader, position, detected_at, paper_state):
    """Open a paper position at the current mark when an eligible position is detected."""
    source_opened_at = _timestamp_from_milliseconds(position.get("openedAt"))
    if source_opened_at is None:
        return None, "missing_or_invalid_source_open_time"
    detection_age = (detected_at - source_opened_at).total_seconds()
    if detection_age < -60:
        return None, "source_open_time_in_future"
    if detection_age > MAX_COPY_ENTRY_AGE_SECONDS:
        return None, "source_position_too_old"

    ends_at = datetime.fromisoformat(paper_state["ends_at"])
    if detected_at > ends_at:
        return None, "paper_test_entry_window_ended"

    side = str(position.get("side") or "").upper()
    if side not in {"LONG", "SHORT"}:
        return None, "unsupported_position_side"
    if str(position.get("pnlCurrency") or "").upper() != "USDT":
        return None, "unsupported_pnl_currency"

    leverage = _number(position.get("leverage"), None)
    mark_price = _number(position.get("markPrice"), None)
    if leverage is None or leverage <= 0:
        return None, "missing_or_invalid_leverage"
    if leverage > MAX_COPY_LEVERAGE:
        return None, "leverage_above_copy_limit"
    if mark_price is None or mark_price <= 0:
        return None, "missing_detection_mark_price"

    entry_fill = _paper_fill_price(mark_price, side, is_entry=True)
    if entry_fill is None:
        return None, "invalid_detection_mark_price"

    margin = _number(paper_state.get("margin_per_trade_usdt"), PAPER_MARGIN_USDT)
    notional = margin * leverage
    quantity = notional / entry_fill
    entry_fee = notional * _number(paper_state.get("fee_rate_per_side"), PAPER_FEE_RATE)
    delay_seconds = (
        (detected_at - source_opened_at).total_seconds()
        if source_opened_at is not None and source_opened_at <= detected_at
        else None
    )

    trade = {
        "trade_id": _paper_trade_key(trader.get("trader_id"), position),
        "trader_id": trader.get("trader_id"),
        "trader_name": trader.get("name"),
        "trader_rank": trader.get("rank"),
        "position_id": position.get("positionId"),
        "position_key": _position_key(position),
        "symbol": position.get("symbol"),
        "side": side,
        "status": "OPEN",
        "currency": "USDT",
        "leverage": leverage,
        "initial_margin_usdt": margin,
        "remaining_margin_usdt": margin,
        "initial_notional_usdt": notional,
        "initial_quantity": quantity,
        "remaining_quantity": quantity,
        "source_size_at_open": _number(position.get("size"), None),
        "last_source_size": _number(position.get("size"), None),
        "source_entry_price": position.get("entryPrice"),
        "detection_mark_price": mark_price,
        "entry_price": entry_fill,
        "entry_slippage_rate": PAPER_SLIPPAGE_RATE,
        "fee_rate_per_side": PAPER_FEE_RATE,
        "entry_fee_usdt": entry_fee,
        "fees_paid_usdt": entry_fee,
        "exit_fees_paid_usdt": 0.0,
        "realized_gross_pnl_usdt": 0.0,
        "unrealized_net_pnl_usdt": 0.0,
        "opened_at_source": source_opened_at.isoformat() if source_opened_at else None,
        "opened_at_detected": detected_at.isoformat(),
        "detection_delay_seconds": delay_seconds,
        "last_mark_price": mark_price,
        "last_mark_updated_at": detected_at.isoformat(),
        "partial_closes": [],
    }
    return trade, None


def update_paper_trade_mark(trade, position, observed_at):
    mark_price = _number(position.get("markPrice"), None)
    if mark_price is None or mark_price <= 0:
        return
    trade["last_mark_price"] = mark_price
    trade["last_mark_updated_at"] = observed_at.isoformat()
    side = trade["side"]
    exit_fill = _paper_fill_price(mark_price, side, is_entry=False)
    direction = 1.0 if side == "LONG" else -1.0
    remaining_quantity = _number(trade.get("remaining_quantity"), 0.0)
    unrealized_gross = direction * (exit_fill - trade["entry_price"]) * remaining_quantity
    estimated_exit_fee = abs(exit_fill * remaining_quantity) * trade["fee_rate_per_side"]
    trade["unrealized_net_pnl_usdt"] = (
        trade["realized_gross_pnl_usdt"]
        + unrealized_gross
        - trade["fees_paid_usdt"]
        - estimated_exit_fee
    )


def apply_paper_partial_close(trade, old_position, new_position, observed_at):
    old_size = abs(_number(old_position.get("size"), 0.0))
    new_size = abs(_number(new_position.get("size"), 0.0))
    if old_size <= 0 or new_size >= old_size:
        return False
    fraction = min(max((old_size - new_size) / old_size, 0.0), 1.0)
    quantity_to_close = trade["remaining_quantity"] * fraction
    mark_price = _number(new_position.get("markPrice"), None)
    if mark_price is None or mark_price <= 0 or quantity_to_close <= 0:
        trade["partial_close_pending_price"] = True
        return False

    exit_fill = _paper_fill_price(mark_price, trade["side"], is_entry=False)
    direction = 1.0 if trade["side"] == "LONG" else -1.0
    gross_pnl = direction * (exit_fill - trade["entry_price"]) * quantity_to_close
    exit_fee = abs(exit_fill * quantity_to_close) * trade["fee_rate_per_side"]
    trade["realized_gross_pnl_usdt"] += gross_pnl
    trade["fees_paid_usdt"] += exit_fee
    trade["exit_fees_paid_usdt"] += exit_fee
    trade["remaining_quantity"] = max(trade["remaining_quantity"] - quantity_to_close, 0.0)
    trade["remaining_margin_usdt"] *= (1 - fraction)
    trade["last_source_size"] = new_size
    trade["partial_close_pending_price"] = False
    trade.setdefault("partial_closes", []).append({
        "observed_at": observed_at.isoformat(),
        "source_size_before": old_size,
        "source_size_after": new_size,
        "fraction_closed": fraction,
        "exit_mark_price": mark_price,
        "exit_fill_price": exit_fill,
        "gross_pnl_usdt": gross_pnl,
        "exit_fee_usdt": exit_fee,
    })
    update_paper_trade_mark(trade, new_position, observed_at)
    return True


def find_closed_history_position(history, trade):
    if not history or history.get("hidden"):
        return None
    positions = history.get("positions") or []
    target_id = trade.get("position_id")
    if target_id is not None:
        for item in positions:
            if str(item.get("positionId")) == str(target_id):
                if str(item.get("status") or "").upper() == "CLOSED" and item.get("closedAt"):
                    return item
        return None

    source_opened_at = datetime.fromisoformat(trade["opened_at_source"])
    candidates = []
    for item in positions:
        if str(item.get("status") or "").upper() != "CLOSED" or not item.get("closedAt"):
            continue
        if item.get("symbol") != trade.get("symbol"):
            continue
        if str(item.get("side") or "").upper() != trade.get("side"):
            continue
        opened_at = _timestamp_from_milliseconds(item.get("openedAt"))
        if opened_at is None or abs((opened_at - source_opened_at).total_seconds()) > 300:
            continue
        candidates.append(item)
    return candidates[0] if candidates else None


def fetch_binance_mark_price(symbol):
    """Fetch the current public Binance Futures mark price; no trading endpoint is used."""
    response = requests.get(
        BINANCE_FUTURES_MARK_PRICE_URL,
        params={"symbol": str(symbol).upper()},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    price = _number(payload.get("markPrice"), None)
    if price is None or price <= 0:
        raise ValueError(f"Invalid Binance mark price for {symbol}")
    return price


def close_paper_trade(trade, history_position, detection_mark_price, detected_at):
    mark_price = _number(detection_mark_price, None)
    if mark_price is None or mark_price <= 0:
        return False
    exit_fill = _paper_fill_price(mark_price, trade["side"], is_entry=False)
    direction = 1.0 if trade["side"] == "LONG" else -1.0
    quantity = _number(trade.get("remaining_quantity"), 0.0)
    gross_pnl = direction * (exit_fill - trade["entry_price"]) * quantity
    exit_fee = abs(exit_fill * quantity) * trade["fee_rate_per_side"]
    trade["realized_gross_pnl_usdt"] += gross_pnl
    trade["fees_paid_usdt"] += exit_fee
    trade["exit_fees_paid_usdt"] += exit_fee
    trade["remaining_quantity"] = 0.0
    trade["remaining_margin_usdt"] = 0.0
    trade["status"] = "CLOSED"
    trade["closed_at_source"] = _timestamp_from_milliseconds(
        history_position.get("closedAt")
    ).isoformat()
    trade["closed_at_detected"] = detected_at.isoformat()
    trade["exit_detection_delay_seconds"] = (
        detected_at - datetime.fromisoformat(trade["closed_at_source"])
    ).total_seconds()
    trade["source_close_price"] = history_position.get("closePrice")
    trade["detection_mark_price_at_exit"] = mark_price
    trade["exit_price"] = exit_fill
    trade["exit_price_source"] = "binance_futures_mark_price_at_detection"
    trade["gross_pnl_usdt"] = trade["realized_gross_pnl_usdt"]
    trade["net_pnl_usdt"] = trade["gross_pnl_usdt"] - trade["fees_paid_usdt"]
    trade["roi"] = trade["net_pnl_usdt"] / trade["initial_margin_usdt"]
    trade["unrealized_net_pnl_usdt"] = 0.0
    return True


def paper_trading_summary(paper_state):
    trades = list((paper_state.get("trades") or {}).values())
    closed = [item for item in trades if item.get("status") == "CLOSED"]
    open_trades = [item for item in trades if item.get("status") == "OPEN"]
    pending = [item for item in trades if item.get("status") == "PENDING_CLOSE"]
    active_trades = open_trades + pending
    wins = [item for item in closed if _number(item.get("net_pnl_usdt")) > 0]
    losses = [item for item in closed if _number(item.get("net_pnl_usdt")) < 0]
    gross_profit = sum(_number(item.get("net_pnl_usdt")) for item in wins)
    gross_loss = abs(sum(_number(item.get("net_pnl_usdt")) for item in losses))
    closed_net = sum(_number(item.get("net_pnl_usdt")) for item in closed)
    open_unrealized = sum(_number(item.get("unrealized_net_pnl_usdt")) for item in active_trades)
    total_net = closed_net + open_unrealized
    starting_balance = _number(
        paper_state.get("starting_balance_usdt"), PAPER_STARTING_BALANCE_USDT
    )
    equity = starting_balance + total_net
    peak = max(_number(paper_state.get("equity_peak_usdt"), starting_balance), equity)
    drawdown = max(peak - equity, 0.0)
    paper_state["equity_peak_usdt"] = peak
    paper_state["max_drawdown_usdt"] = max(
        _number(paper_state.get("max_drawdown_usdt"), 0.0), drawdown
    )
    paper_state["max_drawdown_pct"] = max(
        _number(paper_state.get("max_drawdown_pct"), 0.0),
        (drawdown / peak * 100) if peak > 0 else 0.0,
    )

    by_trader = {}
    for item in trades:
        trader_id = item.get("trader_id")
        bucket = by_trader.setdefault(trader_id, {
            "trader_name": item.get("trader_name"),
            "trades": 0,
            "closed_trades": 0,
            "open_trades": 0,
            "net_pnl_usdt": 0.0,
        })
        bucket["trades"] += 1
        if item.get("status") == "CLOSED":
            bucket["closed_trades"] += 1
            bucket["net_pnl_usdt"] += _number(item.get("net_pnl_usdt"))
        elif item.get("status") in {"OPEN", "PENDING_CLOSE"}:
            bucket["open_trades"] += 1
            bucket["net_pnl_usdt"] += _number(item.get("unrealized_net_pnl_usdt"))

    return {
        "status": paper_state.get("status"),
        "started_at": paper_state.get("started_at"),
        "ends_at": paper_state.get("ends_at"),
        "entry_window_open": paper_state.get("status") == "RUNNING",
        "margin_per_trade_usdt": paper_state.get("margin_per_trade_usdt"),
        "starting_balance_usdt": starting_balance,
        "equity_usdt": equity,
        "total_net_pnl_usdt": total_net,
        "total_roi_pct": total_net / starting_balance * 100 if starting_balance > 0 else None,
        "realized_roi_pct": closed_net / starting_balance * 100 if starting_balance > 0 else None,
        "closed_net_pnl_usdt": closed_net,
        "open_unrealized_net_pnl_usdt": open_unrealized,
        "closed_trades": len(closed),
        "open_trades": len(open_trades),
        "pending_close_trades": len(pending),
        "active_trades_including_pending": len(active_trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": len(wins) / len(closed) if closed else None,
        "profit_factor": gross_profit / gross_loss if gross_loss > 0 else None,
        "max_drawdown_usdt": paper_state.get("max_drawdown_usdt"),
        "max_drawdown_pct": paper_state.get("max_drawdown_pct"),
        "total_margin_open_usdt": sum(
            _number(item.get("remaining_margin_usdt")) for item in active_trades
        ),
        "fees_paid_usdt": sum(_number(item.get("fees_paid_usdt")) for item in trades),
        "rejected_entries": len(paper_state.get("rejected_entries") or []),
        "by_trader": by_trader,
        "assumptions": {
            "fee_rate_per_side": PAPER_FEE_RATE,
            "slippage_rate_per_side": PAPER_SLIPPAGE_RATE,
            "funding_fees": "not_modelled",
            "entry_price": "current mark price at first detection plus adverse slippage",
            "exit_price": "current Binance Futures mark price when closure is confirmed plus adverse slippage",
        },
    }


def _reserve_paper_history_call(paper_state, today):
    if paper_state.get("close_history_calls_date") != today:
        paper_state["close_history_calls_date"] = today
        paper_state["close_history_calls"] = 0
    calls = int(paper_state.get("close_history_calls", 0))
    if calls >= PAPER_CLOSE_HISTORY_CALLS_PER_DAY:
        return False
    paper_state["close_history_calls"] = calls + 1
    return True


def summarize_positions(positions):
    """Build a safe, compact PnL report from an already-fetched position snapshot."""
    pnl_by_currency = {}
    position_rows = []
    for position in positions or []:
        currency = position.get("pnlCurrency") or "UNKNOWN"
        unrealized_pnl = position.get("unrealizedPnl")
        if unrealized_pnl is not None:
            pnl_by_currency[currency] = pnl_by_currency.get(currency, 0.0) + _number(unrealized_pnl)
        source_details = position.get("sourceDetails") or {}
        position_rows.append({
            "symbol": position.get("symbol"),
            "side": position.get("side"),
            "size": position.get("size"),
            "entry_price": position.get("entryPrice"),
            "mark_price": position.get("markPrice"),
            "unrealized_pnl": unrealized_pnl,
            "pnl_currency": currency,
            "roi": position.get("roi"),
            "leverage": position.get("leverage"),
            "realized_pnl": source_details.get("realizedPnl"),
        })
    return {
        "open_position_count": len(positions or []),
        "unrealized_pnl_by_currency": pnl_by_currency,
        "positions": position_rows,
    }


def summarize_history(history):
    """Summarize one Kopyon position-history page without assuming full history."""
    positions = history.get("positions") or []
    counts_by_status = {}
    pnl_by_currency = {}
    pnl_fields = ("grossPnl", "netPnl", "fundingPnl", "tradingFee", "liquidationFee")

    for position in positions:
        status = str(position.get("status") or "UNKNOWN").upper()
        counts_by_status[status] = counts_by_status.get(status, 0) + 1
        currency = position.get("pnlCurrency") or "UNKNOWN"
        for field in pnl_fields:
            value = position.get(field)
            if value is not None:
                currency_summary = pnl_by_currency.setdefault(currency, {})
                currency_summary[field] = currency_summary.get(field, 0.0) + _number(value)

    return {
        "history_hidden": bool(history.get("hidden", False)),
        "history_rows_fetched": len(positions),
        "history_total": history.get("total"),
        "history_has_more": bool(history.get("nextCursor")),
        "history_counts_by_status": counts_by_status,
        "history_pnl_by_currency": pnl_by_currency,
        "history_position_ids": [
            str(position.get("positionId"))
            for position in positions
            if position.get("positionId") is not None
        ],
    }


def summarize_performance(performance):
    """Normalize Kopyon's period-level performance metrics."""
    trades = performance.get("trades")
    wins = performance.get("wins")
    return {
        "period": performance.get("period"),
        "roi": performance.get("roi"),
        "pnl": performance.get("pnl"),
        "copier_pnl": performance.get("copierPnl"),
        "max_drawdown": performance.get("maxDrawdown"),
        "win_rate": performance.get("winRate"),
        "wins": wins,
        "trades": trades,
        "losses": max(int(trades) - int(wins), 0)
        if trades is not None and wins is not None else None,
        "sharpe_ratio": performance.get("sharpeRatio"),
    }


def load_analytics_database(path=ANALYTICS_PATH):
    if not path.exists():
        return {"version": 1, "updated_at": None, "performance_date": None, "traders": {}}
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def save_analytics_database(database, path=ANALYTICS_PATH):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(database, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    temporary.replace(path)

def build_copy_trader_audit_report(selection_diagnostics, analytics_database, selected, observed_at, state_traders=None, selection_updated_at=None):
    """Join leaderboard, selection, profile, performance, and sampled trade-history evidence."""
    analytics_traders = analytics_database.get("traders") or {}
    state_traders = state_traders or {}
    candidate_rows = selection_diagnostics.get("candidate_audit") or []
    if not candidate_rows:
        candidate_rows = [{
            "trader_id": item.get("trader_id"),
            "name": item.get("name"),
            "decision": "SELECTED",
            "selection_rank": item.get("rank"),
            "sharpe_ratio": item.get("sharpe_ratio"),
            "max_drawdown": item.get("max_drawdown"),
            "win_rate": item.get("win_rate"),
            "copier_pnl": item.get("copier_pnl"),
            "pnl": item.get("pnl"),
        } for item in selected]

    rows = []
    for candidate in candidate_rows:
        trader_id = str(candidate.get("trader_id") or "")
        analytics = analytics_traders.get(trader_id) or {}
        state_entry = state_traders.get(trader_id) or {}
        diagnostics = state_entry.get("diagnostics") or {}
        profile = diagnostics.get("profile") or {}
        history = analytics.get("trade_history_sample") or {}
        snapshots = analytics.get("snapshots") or {}
        performance = {
            period: ((snapshots.get(period) or [])[-1] if snapshots.get(period) else None)
            for period in PERFORMANCE_PERIODS
        }
        performance_dates = [
            item.get("observed_at")
            for item in performance.values()
            if isinstance(item, dict) and item.get("observed_at")
        ]
        latest_performance_at = max(performance_dates) if performance_dates else None
        age_days = None
        if latest_performance_at:
            try:
                age_days = max(
                    0.0,
                    (datetime.fromisoformat(observed_at) - datetime.fromisoformat(latest_performance_at)).total_seconds() / 86400,
                )
            except (TypeError, ValueError):
                age_days = None
        rows.append({
            **candidate,
            "performance": performance,
            "performance_freshness": {
                "latest_observed_at": latest_performance_at,
                "age_days": round(age_days, 2) if age_days is not None else None,
                "status": analytics.get("performance_status") or (
                    "STALE_OR_UNVERIFIED" if latest_performance_at else "UNAVAILABLE"
                ),
                "last_attempt_at": analytics.get("performance_last_attempt_at"),
            },
            "trade_history_sample": history,
            "history_last_fetched_at": analytics.get("history_last_fetched_at"),
            "profile": profile if isinstance(profile, dict) else {"status": "unavailable"},
        })

    return {
        "report_version": 1,
        "generated_at": observed_at,
        "ranking_observed_at": selection_updated_at,
        "ranking_source": "Kopyon leaderboard sorted by Sharpe Ratio; weighted rank uses 30D 60% and 90D 40%",
        "selection_policy_changed": False,
        "selection_diagnostics": {
            key: value for key, value in selection_diagnostics.items()
            if key != "candidate_audit"
        },
        "candidate_count": len(rows),
        "selected_count": sum(1 for row in rows if row.get("decision") == "SELECTED"),
        "candidates": rows,
        "limitations": [
            "Leaderboard and period-performance timestamps are shown separately; stale snapshots are not presented as current.",
            "Trade-history coverage is partial and incremental, not a complete account history.",
            "Net PnL is reported only when the provider supplies netPnl; missing net values are not estimated from gross PnL.",
            "Missing metrics remain null and are not treated as zero.",
        ],
    }


def save_copy_trader_audit_report(report, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    temporary.replace(path)


def performance_refresh_due(database, today):
    # Use the last attempt to avoid exhausting the free API quota after failures.
    # Keep performance_date as the last fully successful refresh for reporting.
    previous = database.get("performance_attempt_date") or database.get("performance_date")
    if not previous:
        return True
    try:
        elapsed = (datetime.fromisoformat(today).date() -
                   datetime.fromisoformat(previous).date()).days
    except ValueError:
        return True
    return elapsed >= PERFORMANCE_REFRESH_DAYS

def selection_refresh_due(state, now, force=False):
    """Refresh leaderboard candidates hourly, or immediately for an explicit audit run."""
    if force:
        return True
    selection_updated_at = state.get("selection_updated_at")
    if not selection_updated_at or state.get("selection_policy_version") != 3:
        return True
    try:
        age_seconds = (now - datetime.fromisoformat(selection_updated_at)).total_seconds()
    except (TypeError, ValueError):
        return True
    return age_seconds >= RANKING_REFRESH_SECONDS


def select_history_backfill_traders(selected, observed_date, max_traders=HISTORY_BACKFILL_TRADERS_PER_DAY):
    """Rotate a bounded number of selected traders through one extra history page per day."""
    trader_ids = [item["trader_id"] for item in selected]
    if not trader_ids or max_traders <= 0:
        return set()
    count = min(max_traders, len(trader_ids))
    day_index = datetime.fromisoformat(observed_date).date().toordinal()
    start = (day_index * count) % len(trader_ids)
    return {
        trader_ids[(start + offset) % len(trader_ids)]
        for offset in range(count)
    }


def refresh_candidate_research_queue(existing_queue, candidate_audit, observed_at):
    """Keep only ranked candidates blocked solely by an incomplete closed-USDT history sample."""
    existing = {
        str(item.get("trader_id")): item
        for item in (existing_queue or [])
        if isinstance(item, dict) and item.get("trader_id")
    }
    queue = []
    for candidate in sorted(
        candidate_audit or [],
        key=lambda item: (
            _number(item.get("weighted_rank"), float("inf")),
            str(item.get("trader_id") or ""),
        ),
    ):
        if candidate.get("rejection_reason") != "insufficient_closed_usdt_history":
            continue
        trader_id = str(candidate.get("trader_id") or "").strip()
        if not trader_id:
            continue
        item = existing.get(trader_id, {
            "trader_id": trader_id,
            "first_seen_at": observed_at,
            "status": "PENDING",
            "history_cursor": None,
            "last_attempt_date": None,
            "retry_after_date": None,
            "history_pages_fetched": 0,
        })
        item["name"] = candidate.get("name") or item.get("name") or f"Trader {trader_id[-6:]}"
        item["weighted_rank"] = candidate.get("weighted_rank")
        item["rejection_reason"] = candidate.get("rejection_reason")
        item["last_seen_at"] = observed_at
        if item.get("status") in {"BLOCKED_PROFILE", "READY_FOR_REEVALUATION"}:
            item["status"] = "PENDING"
        queue.append(item)
    return queue


def select_candidate_research_target(queue, observed_date, last_trader_id=None):
    """Select one due research candidate per UTC day, rotating to avoid starvation."""
    due = [
        item for item in (queue or [])
        if item.get("status", "PENDING") == "PENDING"
        and item.get("last_attempt_date") != observed_date
        and (
            not item.get("retry_after_date")
            or str(item.get("retry_after_date")) <= observed_date
        )
    ]
    if not due:
        return None
    if last_trader_id:
        last_index = next(
            (index for index, item in enumerate(due)
             if str(item.get("trader_id")) == str(last_trader_id)),
            None,
        )
        if last_index is not None:
            due = due[last_index + 1:] + due[:last_index + 1]
    return due[0]


def merge_candidate_research_history(analytics_database, trader_id, trader_name, history, observed_at):
    """Persist one bounded history page for a non-selected candidate without altering selection."""
    traders = analytics_database.setdefault("traders", {})
    entry = traders.setdefault(trader_id, {
        "trader_id": trader_id,
        "name": trader_name,
        "snapshots": {period: [] for period in PERFORMANCE_PERIODS},
    })
    entry["name"] = trader_name or entry.get("name")
    stored_trades = entry.setdefault("history_trades", {})
    positions = history.get("positions") or []
    for trade in positions:
        position_id = trade.get("positionId")
        if position_id is not None:
            stored_trades[str(position_id)] = trade

    now_ms = int(datetime.fromisoformat(observed_at).timestamp() * 1000)
    cutoff_90d = now_ms - 90 * 86400000
    entry["history_trades"] = {
        position_id: trade
        for position_id, trade in stored_trades.items()
        if trade.get("closedAt") is not None
        and _number(trade.get("closedAt"), 0) >= cutoff_90d
    }
    entry["history_provider_total"] = history.get("total")
    entry["history_has_more"] = bool(history.get("nextCursor"))
    entry["history_last_fetched_at"] = observed_at
    entry["history_latest_page_rows"] = len(positions)
    entry["history_backfill_cursor"] = history.get("nextCursor")
    entry["history_backfill_pages_total"] = (
        int(entry.get("history_backfill_pages_total", 0)) + 1
    )
    entry["history_backfill_last_fetched_at"] = observed_at

    rows = list(entry["history_trades"].values())
    windows = {
        f"{days}D": _trade_window_stats(rows, now_ms - days * 86400000)
        for days in (7, 30, 90)
    }
    entry["trade_history_sample"] = {
        "unique_positions_stored": len(entry["history_trades"]),
        "provider_total_latest": entry.get("history_provider_total"),
        "latest_page_rows": entry.get("history_latest_page_rows", 0),
        "has_more_pages": entry.get("history_has_more", False),
        "coverage": "PARTIAL_INCREMENTAL_SAMPLE",
        "windows": windows,
    }
    analytics_database["updated_at"] = observed_at
    return trader_copy_quality_profile(entry["history_trades"].values())


def _trade_window_stats(trades, cutoff_ms):
    """Summarize gross and net realized PnL separately without estimating missing fees."""
    grouped = {}
    for trade in trades:
        closed_at = trade.get("closedAt")
        if closed_at is None or _number(closed_at, 0) < cutoff_ms:
            continue
        if str(trade.get("status") or "").upper() != "CLOSED":
            continue
        currency = trade.get("pnlCurrency") or "UNKNOWN"
        gross_pnl = trade.get("grossPnl")
        net_pnl = trade.get("netPnl")
        if gross_pnl is None and net_pnl is None:
            continue
        bucket = grouped.setdefault(currency, {
            "gross_pnls": [], "gross_wins": [], "gross_losses": [],
            "net_pnls": [], "net_wins": [], "net_losses": [],
        })
        if gross_pnl is not None:
            value = _number(gross_pnl)
            bucket["gross_pnls"].append(value)
            if value > 0:
                bucket["gross_wins"].append(value)
            elif value < 0:
                bucket["gross_losses"].append(value)
        if net_pnl is not None:
            value = _number(net_pnl)
            bucket["net_pnls"].append(value)
            if value > 0:
                bucket["net_wins"].append(value)
            elif value < 0:
                bucket["net_losses"].append(value)

    result = {}
    for currency, bucket in grouped.items():
        gross = bucket["gross_pnls"]
        gross_wins = bucket["gross_wins"]
        gross_losses = bucket["gross_losses"]
        net = bucket["net_pnls"]
        net_wins = bucket["net_wins"]
        net_losses = bucket["net_losses"]
        gross_profit = sum(gross_wins)
        gross_loss = abs(sum(gross_losses))
        result[currency] = {
            "closed_trades": max(len(gross), len(net)),
            "wins": len(gross_wins),
            "losses": len(gross_losses),
            "win_rate": len(gross_wins) / len(gross) if gross else None,
            "gross_trade_count": len(gross),
            "gross_pnl": sum(gross) if gross else None,
            "average_trade_gross": sum(gross) / len(gross) if gross else None,
            "wins_gross": len(gross_wins),
            "losses_gross": len(gross_losses),
            "win_rate_gross": len(gross_wins) / len(gross) if gross else None,
            "average_win_gross": gross_profit / len(gross_wins) if gross_wins else None,
            "average_loss_gross": sum(gross_losses) / len(gross_losses) if gross_losses else None,
            "profit_factor_gross": gross_profit / gross_loss if gross_loss > 0 else None,
            "net_trade_count": len(net),
            "net_coverage_ratio": len(net) / max(len(gross), len(net)) if max(len(gross), len(net)) else 0.0,
            "net_pnl": sum(net) if net else None,
            "average_trade_net": sum(net) / len(net) if net else None,
            "wins_net": len(net_wins),
            "losses_net": len(net_losses),
            "win_rate_net": len(net_wins) / len(net) if net else None,
            "average_win_net": sum(net_wins) / len(net_wins) if net_wins else None,
            "average_loss_net": sum(net_losses) / len(net_losses) if net_losses else None,
        }
    return result

def update_analytics_database(database, selected, performance_results, observed_at, history_results=None):
    """Persist period metrics and build a compact, auditable trader scorecard."""
    database = database or {"version": 1, "traders": {}}
    traders = database.setdefault("traders", {})
    observed_date = observed_at[:10]

    for trader in selected:
        trader_id = trader["trader_id"]
        entry = traders.setdefault(trader_id, {
            "trader_id": trader_id,
            "name": trader.get("name"),
            "snapshots": {period: [] for period in PERFORMANCE_PERIODS},
        })
        entry["name"] = trader.get("name")
        entry.setdefault("snapshots", {})
        latest_metrics = {}
        for period in PERFORMANCE_PERIODS:
            entry["snapshots"].setdefault(period, [])
            raw = (performance_results.get(trader_id) or {}).get(period)
            if raw is None:
                continue
            metrics = summarize_performance(raw)
            metrics["observed_at"] = observed_at
            snapshots = entry["snapshots"][period]
            if not snapshots or snapshots[-1].get("observed_date") != observed_date:
                metrics["observed_date"] = observed_date
                snapshots.append(metrics)
            else:
                metrics["observed_date"] = observed_date
                snapshots[-1] = metrics
            entry["snapshots"][period] = snapshots[-120:]
            latest_metrics[period] = metrics

        if history_results and trader_id in history_results:
            history = history_results[trader_id] or {}
            positions = history.get("positions") or []
            stored_trades = entry.setdefault("history_trades", {})
            for trade in positions:
                position_id = trade.get("positionId")
                if position_id is not None:
                    stored_trades[str(position_id)] = trade
            entry["history_trades"] = stored_trades
            entry["history_provider_total"] = history.get("total")
            entry["history_has_more"] = bool(history.get("nextCursor"))
            entry["history_last_fetched_at"] = observed_at
            entry["history_latest_page_rows"] = len(positions)
            if history.get("backfill_attempted"):
                # Keep the last known cursor when the additional page request fails.
                # A failed request must not advance or erase the pagination position.
                if not history.get("backfill_error"):
                    entry["history_backfill_cursor"] = history.get("backfill_next_cursor")
                entry["history_backfill_pages_total"] = (
                    int(entry.get("history_backfill_pages_total", 0))
                    + int(history.get("backfill_pages_fetched", 0))
                )
                entry["history_backfill_last_fetched_at"] = observed_at

        for period in PERFORMANCE_PERIODS:
            snapshots = entry["snapshots"].get(period) or []
            if snapshots:
                latest_metrics[period] = snapshots[-1]

        now_ms = int(datetime.fromisoformat(observed_at).timestamp() * 1000)
        stored_trades = entry.get("history_trades", {})
        cutoff_90d = now_ms - 90 * 86400000
        stored_trades = {
            position_id: trade
            for position_id, trade in stored_trades.items()
            if trade.get("closedAt") is not None
            and _number(trade.get("closedAt"), 0) >= cutoff_90d
        }
        entry["history_trades"] = stored_trades
        stored_trade_rows = list(stored_trades.values())
        trade_windows = {}
        for days in (7, 30, 90):
            trade_windows[f"{days}D"] = _trade_window_stats(
                stored_trade_rows, now_ms - days * 86400000
            )
        entry["trade_history_sample"] = {
            "unique_positions_stored": len(stored_trades),
            "provider_total_latest": entry.get("history_provider_total"),
            "latest_page_rows": entry.get("history_latest_page_rows", 0),
            "has_more_pages": entry.get("history_has_more", False),
            "coverage": "PARTIAL_INCREMENTAL_SAMPLE",
            "windows": trade_windows,
        }

        period_scores = [
            1 if _number(latest_metrics[p].get("pnl")) > 0 else 0
            for p in PERFORMANCE_PERIODS if p in latest_metrics
        ]
        entry["scorecard"] = {
            "latest_by_period": latest_metrics,
            "positive_periods": sum(period_scores),
            "periods_available": len(period_scores),
            "consistency_ratio": (
                sum(period_scores) / len(period_scores) if period_scores else None
            ),
            "data_complete": len(latest_metrics) == len(PERFORMANCE_PERIODS),
        }

    database["updated_at"] = observed_at
    database["selected_trader_count"] = len(selected)
    return database


def _profile_summary(profile):
    source_details = profile.get("sourceDetails") or {}
    return {
        "profile_status": "ok",
        "profile_name": profile.get("name"),
        "portfolio_status": source_details.get("status"),
        "market_type": source_details.get("marketType"),
        "portfolio_type": source_details.get("type"),
        "positions_shared": source_details.get("positionsShared"),
        "last_trade_at": source_details.get("lastTradeAt"),
        "profile_copiers": profile.get("copiers"),
        "profile_aum": profile.get("aum"),
        "profile_currency": source_details.get("currency"),
    }


def _safe_api_error(error):
    response = getattr(error, "response", None)
    status_code = getattr(response, "status_code", None)
    return {
        "status": "error",
        "error_type": type(error).__name__,
        "http_status": status_code,
    }


def _position_key(position):
    position_id = position.get("positionId")
    if position_id:
        return str(position_id)
    return f"{position.get('symbol', '')}:{position.get('side', '')}"


def compare_positions(previous, current, hidden=False):
    """Return position events; never infer closure from a hidden snapshot."""
    if hidden:
        return []
    events = []
    previous = previous or {}
    current = current or {}

    for key, position in current.items():
        old = previous.get(key)
        if old is None:
            events.append(("OPENED", position))
            continue
        old_size = abs(_number(old.get("size")))
        new_size = abs(_number(position.get("size")))
        if new_size > old_size + 1e-12:
            events.append(("INCREASED", position))
        elif new_size < old_size - 1e-12:
            events.append(("REDUCED", position))

    for key, position in previous.items():
        if key not in current:
            events.append(("CLOSED", position))
    return events


def _index_positions(positions):
    return {_position_key(position): position for position in positions or []}


def add_untracked_detected_positions(events, current_positions, paper_trades, trader_id):
    """Treat eligible current positions without a paper record as newly detected."""
    represented = {_position_key(position) for _, position in events}
    for position_key, position in current_positions.items():
        if position_key in represented:
            continue
        trade_key = f"{trader_id}:{position_key}"
        if paper_trades.get(trade_key):
            continue
        leverage = _number(position.get("leverage"), None)
        mark_price = _number(position.get("markPrice"), None)
        side = str(position.get("side") or "").upper()
        currency = str(position.get("pnlCurrency") or "").upper()
        if (
            leverage is not None
            and 0 < leverage <= MAX_COPY_LEVERAGE
            and mark_price is not None
            and mark_price > 0
            and side in {"LONG", "SHORT"}
            and currency == "USDT"
        ):
            events.append(("DETECTED", position))
    return events


def load_state(path=STATE_PATH):
    if not path.exists():
        return {"version": 1, "initialized": False, "traders": {}, "updated_at": None}
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def save_state(state, path=STATE_PATH):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    temporary.replace(path)


def _format_position_event(event_type, trader, position):
    labels = {
        "OPENED": "NEW POSITION",
        "DETECTED": "POSITION DETECTED",
        "INCREASED": "POSITION INCREASED",
        "REDUCED": "POSITION REDUCED",
        "CLOSED": "POSITION CLOSED",
    }
    side = position.get("side", "UNKNOWN")
    symbol = position.get("symbol", "UNKNOWN")
    lines = [
        f"Binance Futures | {labels[event_type]}",
        f"Trader: {trader.get('name')} (Top #{trader.get('rank')})",
        f"Market: {symbol} | Side: {side}",
    ]
    for field, label in (
        ("entryPrice", "Entry"),
        ("markPrice", "Mark"),
        ("size", "Size"),
        ("leverage", "Leverage"),
        ("unrealizedPnl", "Unrealized PnL"),
    ):
        value = position.get(field)
        if value is not None:
            lines.append(f"{label}: {value}")
    lines.append("Observed from public position data; execution time may be delayed.")
    return "\n".join(lines)


def heartbeat_is_due(last_heartbeat_at, now):
    if not last_heartbeat_at:
        return True
    try:
        previous = datetime.fromisoformat(last_heartbeat_at)
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=timezone.utc)
        return (now - previous).total_seconds() >= HEARTBEAT_INTERVAL_SECONDS
    except (TypeError, ValueError):
        return True


def format_monitor_heartbeat(selected, traders_state, paper_summary, now, last_polled_trader=None):
    visible_positions = sum(
        len((entry.get("positions") or {}))
        for entry in traders_state.values()
        if not entry.get("hidden", False)
    )
    hidden_portfolios = sum(
        1 for entry in traders_state.values() if entry.get("hidden", False)
    )
    lines = [
        "Binance Futures | MONITOR HEARTBEAT",
        f"Time: {now.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        "Status: monitor cycle completed",
        f"Eligible traders: {len(selected)}/{TOP_N}",
        f"Last trader checked: {last_polled_trader or 'none'}",
        f"Visible open positions in stored snapshots: {visible_positions}",
        f"Hidden portfolios: {hidden_portfolios}",
        f"Paper test: {paper_summary.get('status', 'UNKNOWN')}",
        f"Paper trades: {paper_summary.get('closed_trades', 0)} closed, "
        f"{paper_summary.get('open_trades', 0)} open",
        f"Paper net PnL: {_number(paper_summary.get('total_net_pnl_usdt')):.4f} USDT",
        f"Paper equity: {_number(paper_summary.get('equity_usdt')):.2f} USDT",
        "No real orders are placed.",
    ]
    return "\n".join(lines)


def send_telegram_message(text):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID secret.")
    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat_id, "text": text},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram rejected the message: {payload}")
    return payload


def _queue_telegram_alerts(state, messages, created_at):
    """Add new alerts to a durable outbox without duplicating pending messages."""
    outbox = state.setdefault("telegram_outbox", [])
    pending_ids = {
        item.get("alert_id")
        for item in outbox
        if isinstance(item, dict) and item.get("alert_id")
    }
    for message in messages:
        alert_id = hashlib.sha256(message.encode("utf-8")).hexdigest()
        if alert_id in pending_ids:
            continue
        outbox.append({
            "alert_id": alert_id,
            "message": message,
            "created_at": created_at,
            "attempts": 0,
        })
        pending_ids.add(alert_id)
    return outbox


def _deliver_telegram_outbox(state, state_path, send_func=None):
    """Deliver queued alerts and persist each acknowledgement independently."""
    sender = send_func or send_telegram_message
    outbox = state.setdefault("telegram_outbox", [])
    delivered = 0

    for item in list(outbox):
        try:
            sender(item["message"])
        except Exception as error:
            item["attempts"] = int(item.get("attempts", 0)) + 1
            item["last_attempt_at"] = datetime.now(timezone.utc).isoformat()
            item["last_error"] = type(error).__name__
            save_state(state, state_path)
            print(json.dumps({
                "telegram_delivery": "failed",
                "alert_id": item.get("alert_id"),
                "error_type": type(error).__name__,
                "pending_alerts": len(outbox),
            }))
            return False, delivered

        alert_id = item.get("alert_id")
        outbox[:] = [
            queued for queued in outbox
            if queued.get("alert_id") != alert_id
        ]
        delivered += 1
        save_state(state, state_path)

    return True, delivered


def run_monitor(client=None, state_path=STATE_PATH, notify=True, analytics_path=None, audit_path=None):
    api_key = os.getenv("KOPYON_API_KEY", "").strip()
    if client is None:
        if not api_key:
            raise RuntimeError("Missing KOPYON_API_KEY GitHub Actions secret.")
        client = KopyonClient(api_key)

    state = load_state(state_path)
    paper_status = (state.get("paper_trading") or {}).get("status")
    if paper_status == "PAUSED":
        print("Paper test and monitor are paused for trader-quality redesign.")
        return state, []
    now = datetime.now(timezone.utc)
    if analytics_path is None:
        analytics_path = ANALYTICS_PATH if Path(state_path) == STATE_PATH else Path(state_path).with_name("binance_copy_trader_analytics.json")
    if audit_path is None:
        audit_path = (
            Path("Data/Reports/CopyTrader/selection_audit.json")
            if Path(state_path) == STATE_PATH
            else Path(state_path).with_name("copy_trader_selection_audit.json")
        )
    analytics_database = load_analytics_database(analytics_path)
    history_map = {
        trader_id: entry.get("history_trades") or {}
        for trader_id, entry in (analytics_database.get("traders") or {}).items()
    }
    strict_history = history_map if history_map else None
    cached_selection = state.get("selection") or []
    selection_updated_at = state.get("selection_updated_at")
    force_selection_refresh = os.getenv("FORCE_TRADER_DIAGNOSTICS", "").lower() == "true"
    refresh_selection = selection_refresh_due(
        state, now, force=force_selection_refresh
    )

    if refresh_selection:
        ranking_30d = client.get_ranked_traders("30D")
        ranking_90d = client.get_ranked_traders("90D")
        profile_map = {
            trader_id: (entry.get("diagnostics") or {}).get("profile")
            for trader_id, entry in (state.get("traders") or {}).items()
            if isinstance((entry.get("diagnostics") or {}).get("profile"), dict)
        }
        profile_map.update(state.get("candidate_research_profiles") or {})
        selected, selection_diagnostics = select_top_traders(
            ranking_30d, ranking_90d, return_diagnostics=True,
            history_trades_by_trader=strict_history,
            profile_by_trader=profile_map,
        )
        selection_updated_at = now.isoformat()
        state["selection_policy_version"] = 3
        state["candidate_research_queue"] = refresh_candidate_research_queue(
            state.get("candidate_research_queue"),
            selection_diagnostics.get("candidate_audit") or [],
            now.isoformat(),
        )
    else:
        selected = cached_selection
        selection_diagnostics = state.get("selection_diagnostics") or {
            "source": "hourly_cached_selection"
        }

    if len(selected) < TOP_N:
        print(f"WARNING: only {len(selected)} eligible traders found; target is {TOP_N}.")

    previous_traders = state.get("traders") or {}
    paper_state = state.get("paper_trading") or initialize_paper_trading(now)
    if paper_state.get("status") == "READY":
        paper_state = initialize_paper_trading(now)
    paper_ends_at = datetime.fromisoformat(paper_state["ends_at"])
    if now >= paper_ends_at and paper_state.get("status") == "RUNNING":
        paper_state["status"] = "COMPLETED"
        paper_state["completed_at"] = now.isoformat()
    messages = []
    trader_reports = []
    today = now.date().isoformat()
    force_diagnostics = force_selection_refresh
    performance_results = {}
    history_results = {}
    performance_succeeded = True
    diagnostics_succeeded = True
    next_traders = dict(previous_traders)
    poll_index = int(state.get("poll_index", 0)) % len(selected) if selected else 0
    traders_to_poll = [selected[poll_index]] if selected else []
    analytics_traders = analytics_database.get("traders") or {}
    polled_analytics = (
        analytics_traders.get(traders_to_poll[0]["trader_id"]) or {}
        if traders_to_poll else {}
    )
    run_performance = bool(traders_to_poll) and performance_refresh_due(
        {"performance_attempt_date": polled_analytics.get("performance_last_attempt_date")},
        today,
    )

    # Refresh diagnostics once per selected trader per UTC day. The monitor polls
    # one trader per run, so a global daily flag would refresh only one trader.
    analytics_traders = analytics_database.get("traders") or {}
    diagnostics_due_ids = {
        item["trader_id"]
        for item in selected
        if force_diagnostics
        or str(
            (analytics_traders.get(item["trader_id"]) or {}).get(
                "history_last_fetched_at"
            ) or ""
        )[:10] != today
    }
    run_diagnostics = force_diagnostics or any(
        item["trader_id"] in diagnostics_due_ids
        for item in traders_to_poll
    )
    history_backfill_ids = (
        select_history_backfill_traders(selected, today)
        if run_diagnostics else set()
    )

    candidate_research_queue = state.get("candidate_research_queue") or []
    candidate_research_profiles = state.get("candidate_research_profiles") or {}
    candidate_research_result = {
        "status": "not_due",
        "trader_id": None,
        "api_calls": 0,
        "history_sample_size": None,
        "queue_pending": sum(
            1 for item in candidate_research_queue
            if item.get("status", "PENDING") == "PENDING"
        ),
    }
    candidate_research_performed = False
    candidate_research_succeeded = True
    if state.get("candidate_research_last_attempt_date") != today:
        research_target = select_candidate_research_target(
            candidate_research_queue,
            today,
            state.get("candidate_research_last_trader_id"),
        )
        if research_target is not None:
            candidate_research_performed = True
            trader_id = str(research_target["trader_id"])
            trader_name = research_target.get("name") or f"Trader {trader_id[-6:]}"
            research_target["last_attempt_date"] = today
            state["candidate_research_last_attempt_date"] = today
            state["candidate_research_last_trader_id"] = trader_id
            candidate_research_result.update({
                "status": "started",
                "trader_id": trader_id,
            })

            profile = candidate_research_profiles.get(trader_id)
            if not isinstance(profile, dict) or profile.get("profile_status") != "ok":
                try:
                    raw_profile = client.get_trader_profile(trader_id)
                    candidate_research_result["api_calls"] += 1
                    profile = _profile_summary(raw_profile)
                    candidate_research_profiles[trader_id] = profile
                except (requests.exceptions.RequestException, RuntimeError, ValueError, AttributeError) as error:
                    candidate_research_succeeded = False
                    research_target["retry_after_date"] = (
                        now.date() + timedelta(days=1)
                    ).isoformat()
                    research_target["last_error"] = _safe_api_error(error)
                    candidate_research_result.update({
                        "status": "profile_error",
                        "error": _safe_api_error(error),
                    })
                    profile = None

            if profile is not None:
                portfolio_status = str(profile.get("portfolio_status") or "").upper()
                shared = profile.get("positions_shared")
                shared_is_false = (
                    shared is False
                    or str(shared).strip().lower() in {"false", "0", "no"}
                )
                profile_allows_copy = (
                    not shared_is_false
                    and not (
                        portfolio_status
                        and portfolio_status != "ACTIVE"
                    )
                )
                if not profile_allows_copy:
                    research_target["status"] = "BLOCKED_PROFILE"
                    research_target["blocked_reason"] = "noncopyable_portfolio"
                    candidate_research_result["status"] = "blocked_profile"
                elif candidate_research_result["status"] != "profile_error":
                    analytics_entry = (
                        analytics_database.get("traders", {}).get(trader_id) or {}
                    )
                    history_cursor = (
                        analytics_entry.get("history_backfill_cursor")
                        or research_target.get("history_cursor")
                    )
                    try:
                        history = client.get_position_history(
                            trader_id,
                            rows=CANDIDATE_RESEARCH_PAGE_SIZE,
                            sort_by="closed",
                            cursor=history_cursor,
                        )
                        candidate_research_result["api_calls"] += 1
                        if history.get("hidden"):
                            research_target["retry_after_date"] = (
                                now.date() + timedelta(
                                    days=CANDIDATE_RESEARCH_HIDDEN_RETRY_DAYS
                                )
                            ).isoformat()
                            candidate_research_result["status"] = "history_hidden"
                        else:
                            quality = merge_candidate_research_history(
                                analytics_database,
                                trader_id,
                                trader_name,
                                history,
                                now.isoformat(),
                            )
                            research_target["history_cursor"] = history.get("nextCursor")
                            research_target["history_pages_fetched"] = (
                                int(research_target.get("history_pages_fetched", 0)) + 1
                            )
                            research_target["history_sample_size"] = quality["sample_size"]
                            research_target["history_required_sample_size"] = quality["required_sample_size"]
                            research_target["last_error"] = None
                            candidate_research_result["history_sample_size"] = quality["sample_size"]
                            if quality["sample_size"] >= quality["required_sample_size"]:
                                research_target["status"] = "READY_FOR_REEVALUATION"
                                research_target["retry_after_date"] = None
                                candidate_research_result["status"] = "ready_for_reevaluation"
                            elif history.get("nextCursor"):
                                research_target["status"] = "PENDING"
                                research_target["retry_after_date"] = (
                                    now.date() + timedelta(days=1)
                                ).isoformat()
                                candidate_research_result["status"] = "history_page_saved"
                            else:
                                research_target["status"] = "PENDING"
                                research_target["retry_after_date"] = (
                                    now.date() + timedelta(
                                        days=CANDIDATE_RESEARCH_EXHAUSTED_RETRY_DAYS
                                    )
                                ).isoformat()
                                candidate_research_result["status"] = "history_exhausted"
                    except (requests.exceptions.RequestException, RuntimeError, ValueError, AttributeError) as error:
                        candidate_research_succeeded = False
                        research_target["retry_after_date"] = (
                            now.date() + timedelta(days=1)
                        ).isoformat()
                        research_target["last_error"] = _safe_api_error(error)
                        candidate_research_result.update({
                            "status": "history_error",
                            "error": _safe_api_error(error),
                        })

            state["candidate_research_profiles"] = candidate_research_profiles
            state["candidate_research_queue"] = candidate_research_queue
            candidate_research_result["queue_pending"] = sum(
                1 for item in candidate_research_queue
                if item.get("status", "PENDING") == "PENDING"
            )

    for trader in traders_to_poll:
        trader_id = trader["trader_id"]
        snapshot = client.get_open_positions(trader_id)
        raw_positions = snapshot.get("positions") or []
        hidden = bool(snapshot.get("hidden", False))
        analytics_trader = (analytics_database.get("traders") or {}).get(trader_id) or {}
        historical_trades = analytics_trader.get("history_trades") or {}
        reference_median_margin = historical_median_margin(historical_trades.values())
        eligible_positions, excluded_positions = filter_position_quality(
            raw_positions, reference_median_margin=reference_median_margin,
            observed_at=now,
        )
        raw_current_index = _index_positions(raw_positions)
        current_index = _index_positions(eligible_positions)
        previous_entry = previous_traders.get(trader_id) or {}
        previous_index = previous_entry.get("positions") or {}
        diagnostics = previous_entry.get("diagnostics") or {}

        if run_performance:
            performance_results[trader_id] = {}
            for period in PERFORMANCE_PERIODS:
                try:
                    raw_performance = client.get_performance(trader_id, period)
                    performance_results[trader_id][period] = raw_performance
                except (requests.exceptions.RequestException, RuntimeError, ValueError, AttributeError) as error:
                    performance_results[trader_id][period] = None
                    performance_succeeded = False
                    print(json.dumps({"performance_error": _safe_api_error(error), "trader_id": trader_id, "period": period}))

        if run_diagnostics:
            try:
                profile = client.get_trader_profile(trader_id)
                diagnostics["profile"] = _profile_summary(profile)
            except (requests.exceptions.RequestException, RuntimeError, ValueError) as error:
                diagnostics["profile"] = _safe_api_error(error)
                diagnostics_succeeded = False

            try:
                history = client.get_position_history(trader_id, rows=20, sort_by="closed")
                history["backfill_attempted"] = trader_id in history_backfill_ids and not history.get("hidden")
                history["backfill_pages_fetched"] = 1 if history.get("positions") else 0
                history["backfill_next_cursor"] = None
                if history["backfill_attempted"] and not history.get("hidden"):
                    previous_cursor = (
                        (analytics_database.get("traders") or {})
                        .get(trader_id, {})
                        .get("history_backfill_cursor")
                    )
                    page_cursor = previous_cursor or history.get("nextCursor")
                    if page_cursor:
                        try:
                            older_page = client.get_position_history(
                                trader_id, rows=20, sort_by="closed", cursor=page_cursor
                            )
                            merged_positions = list(history.get("positions") or [])
                            seen_ids = {
                                str(item.get("positionId"))
                                for item in merged_positions
                                if item.get("positionId") is not None
                            }
                            for item in older_page.get("positions") or []:
                                position_id = item.get("positionId")
                                if position_id is None or str(position_id) not in seen_ids:
                                    merged_positions.append(item)
                                    if position_id is not None:
                                        seen_ids.add(str(position_id))
                            history["positions"] = merged_positions
                            history["nextCursor"] = older_page.get("nextCursor")
                            history["backfill_next_cursor"] = older_page.get("nextCursor")
                            history["backfill_pages_fetched"] = 2
                        except (requests.exceptions.RequestException, RuntimeError, ValueError) as error:
                            history["backfill_error"] = _safe_api_error(error)
                            diagnostics_succeeded = False
                            print(json.dumps({
                                "history_backfill_error": _safe_api_error(error),
                                "trader_id": trader_id,
                            }))
                    else:
                        history["backfill_next_cursor"] = None
                history_results[trader_id] = history
                history_summary = summarize_history(history)
                if history.get("backfill_error"):
                    history_summary["history_backfill_status"] = "error"
                elif history["backfill_attempted"]:
                    history_summary["history_backfill_status"] = (
                        "more_pages" if history.get("backfill_next_cursor") else "complete"
                    )
                    history_summary["history_backfill_pages_fetched"] = history["backfill_pages_fetched"]
                else:
                    history_summary["history_backfill_status"] = "not_scheduled"
                old_history = diagnostics.get("history") or {}
                old_ids = set(old_history.get("history_position_ids") or [])
                # Position history is retained for analytics. Telegram alerts are
                # reserved for observed open-position snapshot changes to avoid
                # sending dozens of delayed historical messages in one daily run.
                if history_summary["history_hidden"]:
                    history_summary["history_position_ids"] = sorted(old_ids)
                diagnostics["history"] = history_summary
            except (requests.exceptions.RequestException, RuntimeError, ValueError) as error:
                diagnostics["history"] = _safe_api_error(error)
                diagnostics_succeeded = False

        profile_report = diagnostics.get("profile") or {"status": "not_checked"}
        history_report = diagnostics.get("history") or {"status": "not_checked"}
        refreshed_history = history_results.get(trader_id) or {}
        quality_history = (
            refreshed_history.get("positions") or []
            if trader_id in history_results
            else list(historical_trades.values())
        )
        quality_history_fetched_at = (
            now.isoformat()
            if trader_id in history_results and not refreshed_history.get("hidden")
            else analytics_trader.get("history_last_fetched_at")
        )
        copy_quality_verified = copy_quality_is_current_and_verified(
            trader, quality_history, quality_history_fetched_at, now
        )
        profile_allows_copy = profile_report.get("positions_shared") is not False
        trader_reports.append({
            "trader": trader.get("name"),
            "trader_id": trader_id,
            "rank": trader.get("rank"),
            "ranking_metrics": {
                "roi": trader.get("roi"),
                "pnl": trader.get("pnl"),
                "copier_pnl": trader.get("copier_pnl"),
                "sharpe_ratio": trader.get("sharpe_ratio"),
                "max_drawdown": trader.get("max_drawdown"),
                "win_rate": trader.get("win_rate"),
            },
            "portfolio_hidden": hidden,
            **summarize_positions(eligible_positions),
            "excluded_position_count": len(excluded_positions),
            "excluded_positions": excluded_positions,
            "historical_median_margin_usdt": reference_median_margin,
            "profile_diagnostics": profile_report,
            "history_diagnostics": {
                key: value for key, value in history_report.items()
                if key != "history_position_ids"
            },
        })

        paper_trades = paper_state.setdefault("trades", {})
        for position_key, position in raw_current_index.items():
            paper_trade = paper_trades.get(f"{trader_id}:{position_key}")
            if paper_trade and paper_trade.get("status") == "OPEN":
                update_paper_trade_mark(paper_trade, position, now)

        can_compare = (
            state.get("initialized")
            and trader_id in previous_traders
            and not hidden
            and not bool(previous_entry.get("hidden", False))
        )
        trader_events = (
            compare_positions(previous_index, raw_current_index, hidden=False)
            if can_compare else []
        )
        trader_events = add_untracked_detected_positions(
            trader_events, current_index, paper_trades, trader_id
        )
        pending_close_for_trader = False

        for event_type, position in trader_events:
            position_key = _position_key(position)
            trade_key = f"{trader_id}:{position_key}"
            paper_trade = paper_trades.get(trade_key)

            if event_type in {"OPENED", "DETECTED"}:
                if position_key not in current_index:
                    continue
                if not copy_quality_verified or not profile_allows_copy:
                    rejection = (
                        "trader_history_quality_not_current_or_verified"
                        if not copy_quality_verified
                        else "trader_portfolio_not_shareable"
                    )
                    paper_state.setdefault("rejected_entries", []).append({
                        "trader_id": trader_id,
                        "trader_name": trader.get("name"),
                        "position_id": position.get("positionId"),
                        "symbol": position.get("symbol"),
                        "side": position.get("side"),
                        "detected_at": now.isoformat(),
                        "reason": rejection,
                    })
                    paper_state["rejected_entries"] = paper_state["rejected_entries"][-200:]
                    messages.append(
                        _format_position_event(event_type, trader, position)
                        + f"\nPaper tracking skipped: {rejection}"
                    )
                    continue
                new_trade, rejection = create_paper_trade(
                    trader, position, now, paper_state
                )
                if new_trade is not None:
                    paper_trades[trade_key] = new_trade
                    update_paper_trade_mark(new_trade, position, now)
                    message = _format_position_event(event_type, trader, position)
                    message += (
                        f"\nPaper trade: $100 USDT margin | {new_trade['leverage']:g}x"
                        f"\nPaper entry fill: {new_trade['entry_price']:.8g}"
                        + (f"\nDetection delay: {new_trade['detection_delay_seconds']:.1f}s"
                         if new_trade["detection_delay_seconds"] is not None
                         else "\nDetection delay: unknown")
                    )
                    messages.append(message)
                else:
                    rejected = {
                        "trader_id": trader_id,
                        "trader_name": trader.get("name"),
                        "position_id": position.get("positionId"),
                        "symbol": position.get("symbol"),
                        "side": position.get("side"),
                        "detected_at": now.isoformat(),
                        "reason": rejection,
                    }
                    paper_state.setdefault("rejected_entries", []).append(rejected)
                    paper_state["rejected_entries"] = paper_state["rejected_entries"][-200:]
                    message = _format_position_event(event_type, trader, position)
                    message += f"\nPaper tracking skipped: {rejection}"
                    messages.append(message)

            elif event_type == "INCREASED":
                if paper_trade and paper_trade.get("status") == "OPEN":
                    paper_trade["last_source_size"] = _number(position.get("size"), None)
                    messages.append(_format_position_event(event_type, trader, position))

            elif event_type == "REDUCED":
                if paper_trade and paper_trade.get("status") == "OPEN":
                    old_position = previous_index.get(position_key) or {}
                    apply_paper_partial_close(
                        paper_trade, old_position, position, now
                    )
                    messages.append(_format_position_event(event_type, trader, position))

            elif event_type == "CLOSED":
                if paper_trade and paper_trade.get("status") in {"OPEN", "PENDING_CLOSE"}:
                    paper_trade["status"] = "PENDING_CLOSE"
                    paper_trade.setdefault("close_detected_at", now.isoformat())
                    pending_close_for_trader = True
                    messages.append(
                        _format_position_event(event_type, trader, position)
                        + "\nPaper result: waiting for close confirmation and detection-time market price."
                    )

        pending_trades = [
            item for item in paper_trades.values()
            if item.get("trader_id") == trader_id
            and item.get("status") == "PENDING_CLOSE"
        ]
        if pending_trades:
            history_for_close = history_results.get(trader_id)
            if history_for_close is None:
                if _reserve_paper_history_call(paper_state, today):
                    try:
                        history_for_close = client.get_position_history(
                            trader_id, rows=20, sort_by="closed"
                        )
                        paper_state["last_close_history_error"] = None
                    except (requests.exceptions.RequestException, RuntimeError, ValueError) as error:
                        paper_state["last_close_history_error"] = {
                            "trader_id": trader_id,
                            "error_type": type(error).__name__,
                            "observed_at": now.isoformat(),
                        }
                        history_for_close = None

            for paper_trade in pending_trades:
                history_position = find_closed_history_position(
                    history_for_close, paper_trade
                )
                if history_position is None:
                    continue
                try:
                    detection_mark = fetch_binance_mark_price(paper_trade["symbol"])
                except (requests.exceptions.RequestException, RuntimeError, ValueError) as error:
                    paper_trade["last_exit_price_error"] = type(error).__name__
                    paper_trade["last_exit_price_attempt_at"] = now.isoformat()
                    continue
                if close_paper_trade(
                    paper_trade, history_position, detection_mark, now
                ):
                    messages.append(
                        f"Binance Futures | PAPER TRADE CLOSED"
                        f"\nTrader: {paper_trade.get('trader_name')}"
                        f"\nMarket: {paper_trade.get('symbol')} | Side: {paper_trade.get('side')}"
                        f"\nNet PnL: {paper_trade['net_pnl_usdt']:.4f} USDT"
                        f"\nROI on $100 margin: {paper_trade['roi'] * 100:.2f}%"
                        f"\nExit detection delay: {paper_trade['exit_detection_delay_seconds']:.1f}s"
                    )

        next_traders[trader_id] = {
            "trader": trader,
            "positions": previous_index if hidden else raw_current_index,
            "excluded_positions": (
                previous_entry.get("excluded_positions") or []
                if hidden else excluded_positions
            ),
            "hidden": hidden,
            "diagnostics": diagnostics,
        }

    if run_performance or run_diagnostics:
        analytics_database = update_analytics_database(
            analytics_database, selected, performance_results, now.isoformat(),
            history_results=history_results,
        )
        if run_performance:
            analytics_database["performance_attempt_date"] = today
            analytics_database["performance_last_attempt_at"] = now.isoformat()
            for trader_id, period_results in performance_results.items():
                trader_entry = (analytics_database.get("traders") or {}).get(trader_id) or {}
                trader_entry["performance_last_attempt_date"] = today
                trader_entry["performance_last_attempt_at"] = now.isoformat()
                trader_entry["performance_observed_at"] = now.isoformat()
                trader_entry["performance_status"] = (
                    "complete"
                    if all(period_results.get(period) is not None for period in PERFORMANCE_PERIODS)
                    else "partial_or_no_data"
                )
                analytics_database.setdefault("traders", {})[trader_id] = trader_entry
            selected_performance_current = all(
                (analytics_database.get("traders") or {}).get(item["trader_id"], {}).get("performance_status") == "complete"
                and not performance_refresh_due(
                    {"performance_attempt_date": (analytics_database.get("traders") or {}).get(item["trader_id"], {}).get("performance_last_attempt_date")},
                    today,
                )
                for item in selected
            )
            analytics_database["performance_status"] = (
                "complete" if selected_performance_current else "refreshing_selected_traders"
            )
            if selected_performance_current:
                analytics_database["performance_date"] = today
        save_analytics_database(analytics_database, analytics_path)
    elif candidate_research_result.get("status") in {
        "history_page_saved", "ready_for_reevaluation", "history_exhausted"
    }:
        save_analytics_database(analytics_database, analytics_path)

    selected_history_fresh = bool(selected) and all(
        str(
            (analytics_database.get("traders", {}).get(item["trader_id"]) or {}).get(
                "history_last_fetched_at"
            ) or ""
        )[:10] == today
        for item in selected
    )
    diagnostics_date = (
        today if selected_history_fresh
        else state.get("diagnostics_date")
    )

    timestamp = now.isoformat()
    if now >= datetime.fromisoformat(paper_state["ends_at"]):
        paper_state["status"] = "COMPLETED"
        paper_state.setdefault("completed_at", timestamp)
    paper_summary = paper_trading_summary(paper_state)
    paper_state["updated_at"] = timestamp
    paper_state.setdefault("equity_snapshots", []).append({
        "observed_at": timestamp,
        "equity_usdt": paper_summary["equity_usdt"],
        "total_net_pnl_usdt": paper_summary["total_net_pnl_usdt"],
    })
    paper_state["equity_snapshots"] = paper_state["equity_snapshots"][-1100:]
    next_state = {
        "version": 2,
        "initialized": True,
        "updated_at": timestamp,
        "diagnostics_date": diagnostics_date,
        "selection": selected,
        "selection_updated_at": selection_updated_at,
        "selection_policy_version": 3,
        "selection_diagnostics": selection_diagnostics,
        "candidate_research_queue": candidate_research_queue,
        "candidate_research_profiles": candidate_research_profiles,
        "candidate_research_last_attempt_date": state.get("candidate_research_last_attempt_date"),
        "candidate_research_last_trader_id": state.get("candidate_research_last_trader_id"),
        "poll_index": (poll_index + 1) % len(selected) if selected else 0,
        "last_polled_trader_id": traders_to_poll[0]["trader_id"] if traders_to_poll else None,
        "traders": next_traders,
        "paper_trading": paper_state,
        "telegram_outbox": state.get("telegram_outbox") or [],
    }
    heartbeat_sent_at = state.get("last_heartbeat_at")
    if notify and heartbeat_is_due(heartbeat_sent_at, now):
        last_polled_name = (
            traders_to_poll[0].get("name") if traders_to_poll else None
        )
        messages.append(format_monitor_heartbeat(
            selected, next_traders, paper_summary, now,
            last_polled_trader=last_polled_name,
        ))
        next_state["last_heartbeat_at"] = timestamp

    _queue_telegram_alerts(next_state, messages, timestamp)
    audit_report = build_copy_trader_audit_report(
        selection_diagnostics,
        analytics_database,
        selected,
        timestamp,
        state_traders=next_traders,
        selection_updated_at=selection_updated_at,
    )
    audit_report["candidate_research"] = {
        "pending_candidates": sum(
            1 for item in candidate_research_queue
            if item.get("status", "PENDING") == "PENDING"
        ),
        "last_attempt_date": next_state.get("candidate_research_last_attempt_date"),
        "last_researched_trader_id": next_state.get("candidate_research_last_trader_id"),
        "latest_result": candidate_research_result,
        "daily_candidate_limit": CANDIDATE_RESEARCH_PER_DAY,
        "max_history_pages_per_attempt": 1,
    }
    save_copy_trader_audit_report(audit_report, audit_path)
    save_state(next_state, state_path)

    telegram_delivery_success = None
    telegram_delivered = 0
    if notify:
        telegram_delivery_success, telegram_delivered = _deliver_telegram_outbox(
            next_state, state_path
        )

    run_status = "ok"
    if not selected:
        run_status = "no_eligible_traders"
    elif (
        (run_performance and not performance_succeeded)
        or (run_diagnostics and not diagnostics_succeeded)
        or (candidate_research_performed and not candidate_research_succeeded)
        or (notify and not telegram_delivery_success)
    ):
        run_status = "partial"

    print(json.dumps({
        "status": run_status,
        "selected_traders": len(selected),
        "selection_diagnostics": selection_diagnostics,
        "candidate_research": candidate_research_result,
        "diagnostics_ran": run_diagnostics,
        "performance_ran": run_performance,
        "performance_refresh_date": analytics_database.get("performance_date"),
        "performance_success": performance_succeeded if run_performance else None,
        "analytics_database_path": str(analytics_path),
        "selection_audit_report_path": str(audit_path),
        "selection_audit_candidate_count": audit_report["candidate_count"],
        "analytics_scorecards": {
            item.get("trader_id"): (analytics_database.get("traders", {}).get(item.get("trader_id"), {}).get("scorecard"))
            for item in selected
        },
        "trade_history_samples": {
            item.get("trader_id"): (analytics_database.get("traders", {}).get(item.get("trader_id"), {}).get("trade_history_sample"))
            for item in selected
        },
        "diagnostics_date": diagnostics_date,
        "diagnostics_success": diagnostics_succeeded if run_diagnostics else None,
        "trader_reports": trader_reports,
        "position_alerts": len(messages),
        "paper_trading": paper_summary,
        "paper_close_history_calls_today": paper_state.get("close_history_calls", 0),
        "excluded_positions_this_run": sum(
            len(item.get("excluded_positions") or []) for item in trader_reports
        ),
        "position_quality_filter": {
            "max_copy_leverage": MAX_COPY_LEVERAGE,
            "max_margin_usdt": MAX_HIGH_LEVERAGE_MARGIN_USDT,
        },
        "telegram_delivered": telegram_delivered,
        "telegram_delivery_success": telegram_delivery_success,
        "telegram_pending_alerts": len(next_state.get("telegram_outbox") or []),
        "hidden_portfolios": sum(1 for item in next_traders.values() if item["hidden"]),
        "updated_at": timestamp,
    }, ensure_ascii=False, indent=2))
    return next_state, messages


if __name__ == "__main__":
    run_monitor()
