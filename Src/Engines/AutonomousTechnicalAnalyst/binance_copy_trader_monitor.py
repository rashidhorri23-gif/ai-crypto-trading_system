"""Monitor public Binance Futures Copy Trading portfolios through Kopyon.

This module observes public position snapshots only. It never places orders.
The free-plan mode polls one selected trader every 10 minutes in rotation.
Leaderboard selection is refreshed hourly to keep estimated usage below
10,000 requests per 30-day month.
"""

import hashlib
import json
import os
import statistics
from pathlib import Path
from datetime import datetime, timezone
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
REQUEST_TIMEOUT = 30
HIGH_LEVERAGE_FILTER_THRESHOLD = 50.0
MAX_HIGH_LEVERAGE_MARGIN_USDT = 10.0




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


def select_top_traders(rankings_30d, rankings_90d, limit=TOP_N, return_diagnostics=False):
    """Blend 30D and 90D leaderboard ranks, then apply risk sanity checks."""
    candidates = {}
    missing_trader_id = 0

    for period_weight, traders in ((0.60, rankings_30d), (0.40, rankings_90d)):
        for rank, trader in enumerate(traders, start=1):
            trader_id = str(trader.get("traderId") or "").strip()
            if not trader_id:
                missing_trader_id += 1
                continue
            item = candidates.setdefault(
                trader_id,
                {"trader": trader, "weighted_rank": 0.0, "weight_seen": 0.0},
            )
            item["weighted_rank"] += rank * period_weight
            item["weight_seen"] += period_weight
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
        "rejected_drawdown_over_50pct": 0,
        "rejected_nonpositive_copier_pnl": 0,
    }
    eligible = []
    for trader_id, item in candidates.items():
        trader = item["trader"]
        sharpe = _number(trader.get("sharpeRatio"), 0.0)
        drawdown = _number(trader.get("maxDrawdown"), 0.0)
        copier_pnl = trader.get("copierPnl")
        if sharpe <= 0:
            diagnostics["rejected_nonpositive_sharpe"] += 1
            continue
        if drawdown > 0.50:
            diagnostics["rejected_drawdown_over_50pct"] += 1
            continue
        if copier_pnl is not None and _number(copier_pnl) <= 0:
            diagnostics["rejected_nonpositive_copier_pnl"] += 1
            continue
        average_rank = item["weighted_rank"] / max(item["weight_seen"], 0.01)
        eligible.append((average_rank, trader_id, trader))

    diagnostics["eligible_candidates"] = len(eligible)
    eligible.sort(key=lambda row: (row[0], -_number(row[2].get("sharpeRatio"))))
    selected = []
    for rank, (_, trader_id, trader) in enumerate(eligible[:limit], start=1):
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
        })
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


def position_quality_rejection(position, reference_median_margin=None):
    """Return an audit reason for a high-leverage position with negligible margin."""
    leverage = _number(position.get("leverage"), None)
    if leverage is None or leverage < HIGH_LEVERAGE_FILTER_THRESHOLD:
        return None

    currency = str(position.get("pnlCurrency") or "").upper()
    if currency not in {"USD", "USDT", "USDC", "BUSD"}:
        return None

    source_details = position.get("sourceDetails") or {}
    notional = _number(source_details.get("notional"), None)
    if notional is None or notional <= 0:
        market_type = str(source_details.get("marketType") or "").upper()
        size = _number(position.get("size"), None)
        entry_price = _number(position.get("entryPrice"), None)
        if market_type == "CM" or size is None or entry_price is None:
            notional = None
        else:
            notional = abs(size * entry_price)

    margin = _number(position.get("margin"), None)
    if margin is None and notional is not None and leverage > 0:
        margin = notional / leverage

    if margin is None:
        return None

    absolute_low_margin = margin <= MAX_HIGH_LEVERAGE_MARGIN_USDT
    relative_low_margin = (
        reference_median_margin is not None
        and reference_median_margin > 0
        and margin <= reference_median_margin * 0.10
    )
    if not absolute_low_margin and not relative_low_margin:
        return None

    return {
        "reason": (
            "high_leverage_low_margin"
            if absolute_low_margin else "high_leverage_below_trader_baseline"
        ),
        "leverage": leverage,
        "notional": notional,
        "margin": margin,
        "currency": currency,
        "reference_median_margin": reference_median_margin,
        "relative_margin_ratio": (
            margin / reference_median_margin
            if reference_median_margin else None
        ),
        "leverage_threshold": HIGH_LEVERAGE_FILTER_THRESHOLD,
        "max_margin_threshold": MAX_HIGH_LEVERAGE_MARGIN_USDT,
        "relative_margin_threshold": 0.10,
    }


def filter_position_quality(positions, reference_median_margin=None):
    """Separate eligible positions from suspicious positions kept for audit."""
    eligible = []
    excluded = []
    for position in positions or []:
        rejection = position_quality_rejection(
            position, reference_median_margin=reference_median_margin
        )
        if rejection is None:
            eligible.append(position)
        else:
            excluded.append({
                "position": position,
                "filter": rejection,
            })
    return eligible, excluded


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


def _trade_window_stats(trades, cutoff_ms):
    grouped = {}
    for trade in trades:
        closed_at = trade.get("closedAt")
        if closed_at is None or _number(closed_at, 0) < cutoff_ms:
            continue
        if str(trade.get("status") or "").upper() != "CLOSED":
            continue
        currency = trade.get("pnlCurrency") or "UNKNOWN"
        pnl = trade.get("grossPnl")
        if pnl is None:
            continue
        bucket = grouped.setdefault(currency, {"pnls": [], "wins": [], "losses": []})
        value = _number(pnl)
        bucket["pnls"].append(value)
        if value > 0:
            bucket["wins"].append(value)
        elif value < 0:
            bucket["losses"].append(value)

    result = {}
    for currency, bucket in grouped.items():
        pnls = bucket["pnls"]
        wins = bucket["wins"]
        losses = bucket["losses"]
        gross_profit = sum(wins)
        gross_loss = abs(sum(losses))
        result[currency] = {
            "closed_trades": len(pnls),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": len(wins) / len(pnls) if pnls else None,
            "gross_pnl": sum(pnls),
            "average_win_gross": gross_profit / len(wins) if wins else None,
            "average_loss_gross": sum(losses) / len(losses) if losses else None,
            "profit_factor_gross": gross_profit / gross_loss if gross_loss > 0 else None,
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


def run_monitor(client=None, state_path=STATE_PATH, notify=True, analytics_path=None):
    api_key = os.getenv("KOPYON_API_KEY", "").strip()
    if client is None:
        if not api_key:
            raise RuntimeError("Missing KOPYON_API_KEY GitHub Actions secret.")
        client = KopyonClient(api_key)

    state = load_state(state_path)
    now = datetime.now(timezone.utc)
    cached_selection = state.get("selection") or []
    selection_updated_at = state.get("selection_updated_at")
    refresh_selection = not cached_selection or not selection_updated_at
    if not refresh_selection:
        try:
            age_seconds = (now - datetime.fromisoformat(selection_updated_at)).total_seconds()
            refresh_selection = age_seconds >= RANKING_REFRESH_SECONDS
        except (TypeError, ValueError):
            refresh_selection = True

    if refresh_selection:
        ranking_30d = client.get_ranked_traders("30D")
        ranking_90d = client.get_ranked_traders("90D")
        selected, selection_diagnostics = select_top_traders(
            ranking_30d, ranking_90d, return_diagnostics=True
        )
        selection_updated_at = now.isoformat()
    else:
        selected = cached_selection
        selection_diagnostics = state.get("selection_diagnostics") or {
            "source": "hourly_cached_selection"
        }

    if len(selected) < TOP_N:
        print(f"WARNING: only {len(selected)} eligible traders found; target is {TOP_N}.")

    if analytics_path is None:
        analytics_path = ANALYTICS_PATH if Path(state_path) == STATE_PATH else Path(state_path).with_name("binance_copy_trader_analytics.json")
    analytics_database = load_analytics_database(analytics_path)
    previous_traders = state.get("traders") or {}
    messages = []
    trader_reports = []
    today = now.date().isoformat()
    force_diagnostics = os.getenv("FORCE_TRADER_DIAGNOSTICS", "").lower() == "true"
    run_diagnostics = force_diagnostics or state.get("diagnostics_date") != today
    # Historical performance refresh is paused during the prospective forward test.
    # This preserves the free API quota for frequent open-position monitoring.
    run_performance = False
    history_backfill_ids = (
        select_history_backfill_traders(selected, today)
        if run_diagnostics else set()
    )
    performance_results = {}
    history_results = {}
    performance_succeeded = True
    diagnostics_succeeded = True
    next_traders = dict(previous_traders)
    poll_index = int(state.get("poll_index", 0)) % len(selected) if selected else 0
    traders_to_poll = [selected[poll_index]] if selected else []

    for trader in traders_to_poll:
        trader_id = trader["trader_id"]
        snapshot = client.get_open_positions(trader_id)
        raw_positions = snapshot.get("positions") or []
        hidden = bool(snapshot.get("hidden", False))
        analytics_trader = (analytics_database.get("traders") or {}).get(trader_id) or {}
        historical_trades = analytics_trader.get("history_trades") or {}
        reference_median_margin = historical_median_margin(historical_trades.values())
        eligible_positions, excluded_positions = filter_position_quality(
            raw_positions, reference_median_margin=reference_median_margin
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

        can_compare = (
            state.get("initialized")
            and trader_id in previous_traders
            and not hidden
            and not bool(previous_entry.get("hidden", False))
        )
        if can_compare:
            # A position filtered out by quality rules is not a closure.
            comparable_previous = {
                key: position
                for key, position in previous_index.items()
                if key not in raw_current_index or key in current_index
            }
            for event_type, position in compare_positions(
                comparable_previous, current_index, hidden=False
            ):
                messages.append(_format_position_event(event_type, trader, position))

        next_traders[trader_id] = {
            "trader": trader,
            "positions": previous_index if hidden else current_index,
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
            if performance_succeeded and selected:
                analytics_database["performance_date"] = today
                analytics_database["performance_status"] = "complete"
            else:
                analytics_database["performance_status"] = "partial_or_no_data"
        save_analytics_database(analytics_database, analytics_path)

    if run_diagnostics:
        diagnostics_date = today
    else:
        diagnostics_date = state.get("diagnostics_date")

    timestamp = now.isoformat()
    next_state = {
        "version": 2,
        "initialized": True,
        "updated_at": timestamp,
        "diagnostics_date": diagnostics_date,
        "selection": selected,
        "selection_updated_at": selection_updated_at,
        "selection_diagnostics": selection_diagnostics,
        "poll_index": (poll_index + 1) % len(selected) if selected else 0,
        "last_polled_trader_id": traders_to_poll[0]["trader_id"] if traders_to_poll else None,
        "traders": next_traders,
        "telegram_outbox": state.get("telegram_outbox") or [],
    }
    _queue_telegram_alerts(next_state, messages, timestamp)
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
        or (notify and not telegram_delivery_success)
    ):
        run_status = "partial"

    print(json.dumps({
        "status": run_status,
        "selected_traders": len(selected),
        "selection_diagnostics": selection_diagnostics,
        "diagnostics_ran": run_diagnostics,
        "performance_ran": run_performance,
        "performance_refresh_date": analytics_database.get("performance_date"),
        "performance_success": performance_succeeded if run_performance else None,
        "analytics_database_path": str(analytics_path),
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
        "excluded_positions_this_run": sum(
            len(item.get("excluded_positions") or []) for item in trader_reports
        ),
        "position_quality_filter": {
            "high_leverage_threshold": HIGH_LEVERAGE_FILTER_THRESHOLD,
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
