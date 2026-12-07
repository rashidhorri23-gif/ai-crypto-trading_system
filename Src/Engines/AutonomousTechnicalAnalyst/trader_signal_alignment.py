"""Read-only comparison of BTC AI analyses with selected copy-trader executions.

This module never changes signals, trader selection, paper trading, or exchange orders.
It compares observed BTC trade direction and entry/exit prices only where timestamps overlap.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[3]
SIGNAL_HISTORY_FILE = ROOT_DIR / "Data" / "Signals" / "btc_analysis_history.json"
ANALYTICS_FILE = ROOT_DIR / "Data" / "Signals" / "binance_copy_trader_analytics.json"
TRADER_STATE_FILE = ROOT_DIR / "Data" / "Signals" / "binance_copy_trader_state.json"
OUTPUT_DIR = ROOT_DIR / "Data" / "Reports" / "TraderSignalAlignment"
MAX_COPY_LEVERAGE = 10.0
WAIT_COMPARISON_HOURS = 4.0
DEFAULT_MARKET_ENTRY_WINDOW_SECONDS = 600


def _load_json(path):
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _timestamp(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 100_000_000_000:
            number /= 1000.0
        if number <= 0:
            return None
        return number
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return None


def _iso(timestamp):
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _symbol(value):
    return "".join(character for character in str(value or "").upper() if character.isalnum()).replace("XBT", "BTC")


def _entry_fields(signal):
    entry = signal.get("entry") or {}
    entry_type = str(entry.get("type") or entry.get("entry_type") or "").upper()
    price = _number(
        entry.get("price")
        if entry.get("price") is not None
        else entry.get("entry_price")
    )
    expiry = (
        entry.get("expires_at")
        or entry.get("entry_expires_at")
        or signal.get("entry_expires_at")
    )
    return entry_type, price, _timestamp(expiry)


def _signal_window(signal, generated_at):
    decision = str(signal.get("decision") or "").upper()
    entry_type, _, expiry = _entry_fields(signal)
    if decision == "WAIT":
        return generated_at + WAIT_COMPARISON_HOURS * 3600
    if decision not in {"LONG", "SHORT"}:
        return None
    if entry_type == "LIMIT":
        return expiry
    if entry_type == "MARKET":
        return generated_at + DEFAULT_MARKET_ENTRY_WINDOW_SECONDS
    return None


def _has_explicit_tpsl(trade):
    sources = [trade, trade.get("sourceDetails") or {}]
    for source in sources:
        for key, value in source.items():
            normalized = str(key).lower().replace("_", "")
            if ("takeprofit" in normalized or normalized in {"tp", "tpprice", "tpordpx"}
                    or "stoploss" in normalized or normalized in {"sl", "slprice", "slordpx"}):
                if value not in (None, "", 0, "0"):
                    return True
    return False


def _collect_trades(analytics, state):
    selected = state.get("selection") or []
    selected_by_id = {
        str(item.get("trader_id") or item.get("traderId")): item
        for item in selected
        if item.get("trader_id") or item.get("traderId")
    }
    traders = analytics.get("traders") or {}
    rows = []
    coverage = []

    for trader_id, selected_item in selected_by_id.items():
        analytics_trader = traders.get(trader_id) or {}
        name = selected_item.get("name") or analytics_trader.get("name") or trader_id
        history = analytics_trader.get("history_trades") or {}
        history_count = 0
        for position_id, trade in history.items():
            if _symbol(trade.get("symbol")) != "BTCUSDT":
                continue
            if str(trade.get("status") or "").upper() != "CLOSED":
                continue
            opened_at = _timestamp(trade.get("openedAt"))
            closed_at = _timestamp(trade.get("closedAt"))
            if opened_at is None or closed_at is None or closed_at < opened_at:
                continue
            leverage = _number(trade.get("leverage"))
            rows.append({
                "position_id": str(position_id),
                "trader_id": trader_id,
                "trader_name": name,
                "symbol": "BTCUSDT",
                "side": str(trade.get("side") or "").upper(),
                "status": "CLOSED",
                "opened_at": opened_at,
                "closed_at": closed_at,
                "entry_price": _number(trade.get("entryPrice")),
                "close_price": _number(trade.get("closePrice")),
                "leverage": leverage,
                "roi": _number(trade.get("roi")),
                "gross_pnl": _number(trade.get("grossPnl")),
                "pnl_currency": trade.get("pnlCurrency"),
                "explicit_tpsl_available": _has_explicit_tpsl(trade),
                "source": "closed_history",
            })
            history_count += 1

        state_trader = (state.get("traders") or {}).get(trader_id) or {}
        hidden = bool(state_trader.get("hidden"))
        open_count = 0
        if not hidden:
            positions = state_trader.get("positions") or {}
            iterable = positions.values() if isinstance(positions, dict) else positions
            for index, trade in enumerate(iterable):
                if _symbol(trade.get("symbol")) != "BTCUSDT":
                    continue
                opened_at = _timestamp(trade.get("openedAt") or trade.get("openTime") or trade.get("createdAt"))
                if opened_at is None:
                    continue
                leverage = _number(trade.get("leverage"))
                rows.append({
                    "position_id": str(trade.get("positionId") or f"open-{trader_id}-{index}"),
                    "trader_id": trader_id,
                    "trader_name": name,
                    "symbol": "BTCUSDT",
                    "side": str(trade.get("side") or "").upper(),
                    "status": "OPEN",
                    "opened_at": opened_at,
                    "closed_at": None,
                    "entry_price": _number(trade.get("entryPrice")),
                    "close_price": None,
                    "leverage": leverage,
                    "roi": _number(trade.get("roi")),
                    "gross_pnl": _number(trade.get("unrealizedPnl")),
                    "pnl_currency": trade.get("pnlCurrency"),
                    "explicit_tpsl_available": _has_explicit_tpsl(trade),
                    "source": "open_snapshot",
                })
                open_count += 1

        coverage.append({
            "trader_name": name,
            "history_rows_stored": len(history),
            "btc_closed_rows_stored": history_count,
            "open_btc_positions_visible": open_count,
            "portfolio_hidden": hidden,
            "history_last_fetched_at": analytics_trader.get("history_last_fetched_at"),
            "history_coverage": (
                analytics_trader.get("trade_history_sample") or {}
            ).get("coverage", "UNKNOWN"),
            "provider_history_total": analytics_trader.get("history_provider_total"),
        })

    # Prefer the historical record if the same position is also present in the open snapshot.
    deduplicated = {}
    for row in rows:
        key = (row["trader_id"], row["position_id"])
        previous = deduplicated.get(key)
        if previous is None or row["status"] == "CLOSED":
            deduplicated[key] = row
    return list(deduplicated.values()), coverage, len(selected_by_id)


def _distance_pct(price, level):
    if price is None or level is None or price <= 0:
        return None
    return abs(price - level) / price * 100.0


def _match_trade_to_signal(trade, signals):
    candidates = []
    for signal in signals:
        generated_at = signal["_generated_at"]
        if generated_at > trade["opened_at"]:
            continue
        decision = str(signal.get("decision") or "").upper()
        window_end = signal["_window_end"]
        if window_end is None or trade["opened_at"] > window_end:
            continue
        if decision not in {"LONG", "SHORT", "WAIT"}:
            continue
        candidates.append(signal)
    return max(candidates, key=lambda item: item["_generated_at"]) if candidates else None


def build_alignment_report(signal_history, analytics, trader_state, generated_at=None):
    """Build a reproducible alignment report from the three persisted source files."""
    generated_at = generated_at or datetime.now(timezone.utc).isoformat()
    signal_rows = signal_history.get("analyses") or []
    signals = []
    for item in signal_rows:
        if not isinstance(item, dict):
            continue
        created = _timestamp(item.get("generated_at"))
        if created is None:
            continue
        signal = dict(item)
        signal["_generated_at"] = created
        signal["_window_end"] = _signal_window(signal, created)
        signals.append(signal)
    signals.sort(key=lambda item: item["_generated_at"])

    trades, trader_coverage, selected_count = _collect_trades(analytics, trader_state)
    valid_trades = [
        item for item in trades
        if item["side"] in {"LONG", "SHORT"}
    ]
    copyable_trades = [
        item for item in valid_trades
        if item["leverage"] is not None and 0 < item["leverage"] <= MAX_COPY_LEVERAGE
    ]
    high_leverage_trades = [
        item for item in valid_trades
        if item["leverage"] is not None and item["leverage"] > MAX_COPY_LEVERAGE
    ]
    unknown_leverage_trades = [
        item for item in valid_trades if item["leverage"] is None or item["leverage"] <= 0
    ]

    side_stats = {}
    for label, sample in (("all_observed", valid_trades), ("copyable_leverage_only", copyable_trades)):
        side_stats[label] = {}
        for side in ("LONG", "SHORT"):
            side_rows = [item for item in sample if item["side"] == side]
            closed_rows = [item for item in side_rows if item["status"] == "CLOSED"]
            winners = [item for item in closed_rows if item["gross_pnl"] is not None and item["gross_pnl"] > 0]
            losers = [item for item in closed_rows if item["gross_pnl"] is not None and item["gross_pnl"] < 0]
            side_stats[label][side] = {
                "trades": len(side_rows),
                "closed_trades": len(closed_rows),
                "profitable_closed_trades": len(winners),
                "losing_closed_trades": len(losers),
                "gross_pnl_known_trades": sum(1 for item in closed_rows if item["gross_pnl"] is not None),
                "gross_pnl": sum(item["gross_pnl"] for item in closed_rows if item["gross_pnl"] is not None),
                "positive_roi_count": sum(1 for item in closed_rows if item["roi"] is not None and item["roi"] > 0),
                "negative_roi_count": sum(1 for item in closed_rows if item["roi"] is not None and item["roi"] < 0),
            }

    trade_matches_by_signal = {}
    for trade in copyable_trades:
        matched_signal = _match_trade_to_signal(trade, signals)
        if matched_signal is not None:
            trade_matches_by_signal.setdefault(
                matched_signal.get("analysis_id"), []
            ).append(trade)

    signal_comparisons = []
    for signal in signals:
        decision = str(signal.get("decision") or "").upper()
        created = signal["_generated_at"]
        matched = []
        active_at_signal = []
        for trade in copyable_trades:
            if trade["opened_at"] <= created and (
                trade["closed_at"] is None or trade["closed_at"] >= created
            ):
                active_at_signal.append(trade)
        matched = trade_matches_by_signal.get(signal.get("analysis_id"), [])

        aligned = [item for item in matched if decision in {"LONG", "SHORT"} and item["side"] == decision]
        contradicted = [item for item in matched if decision in {"LONG", "SHORT"} and item["side"] != decision]
        wait_entries = matched if decision == "WAIT" else []
        entry_type, signal_entry, expiry = _entry_fields(signal)
        sl = _number(signal.get("stop_loss") if signal.get("stop_loss") is not None else signal.get("sl"))
        tp1 = _number(signal.get("take_profit_1") if signal.get("take_profit_1") is not None else signal.get("tp1"))

        match_rows = []
        for trade in matched:
            gap = None
            if signal_entry is not None and trade["entry_price"] is not None and signal_entry > 0:
                gap = (trade["entry_price"] - signal_entry) / signal_entry * 100.0
            entry_adverse_gap = None
            if gap is not None and trade["side"] == decision:
                entry_adverse_gap = gap if decision == "LONG" else -gap
            close_price = trade["close_price"]
            tp1_reached_at_close = None
            sl_reached_at_close = None
            if close_price is not None and trade["side"] in {"LONG", "SHORT"}:
                if tp1 is not None:
                    tp1_reached_at_close = (
                        close_price >= tp1 if trade["side"] == "LONG"
                        else close_price <= tp1
                    )
                if sl is not None:
                    sl_reached_at_close = (
                        close_price <= sl if trade["side"] == "LONG"
                        else close_price >= sl
                    )
            duration_minutes = (
                (trade["closed_at"] - trade["opened_at"]) / 60.0
                if trade["closed_at"] is not None else None
            )
            match_rows.append({
                "trader_name": trade["trader_name"],
                "side": trade["side"],
                "status": trade["status"],
                "opened_at": _iso(trade["opened_at"]),
                "closed_at": _iso(trade["closed_at"]),
                "trade_duration_minutes": duration_minutes,
                "trader_entry_price": trade["entry_price"],
                "trader_close_price": close_price,
                "entry_price_difference_pct_vs_ai": gap,
                "entry_adverse_gap_pct_vs_ai": entry_adverse_gap,
                "trader_leverage": trade["leverage"],
                "trader_roi": trade["roi"],
                "trader_gross_pnl": trade["gross_pnl"],
                "exit_distance_to_ai_tp1_pct": _distance_pct(close_price, tp1),
                "exit_distance_to_ai_sl_pct": _distance_pct(close_price, sl),
                "exit_price_at_or_beyond_ai_tp1": tp1_reached_at_close,
                "exit_price_at_or_beyond_ai_sl": sl_reached_at_close,
                "explicit_trader_tpsl_available": trade["explicit_tpsl_available"],
            })

        signal_comparisons.append({
            "analysis_id": signal.get("analysis_id"),
            "generated_at": _iso(created),
            "decision": decision,
            "confidence": _number(signal.get("confidence")),
            "entry_type": entry_type or None,
            "ai_entry_price": signal_entry,
            "ai_entry_expires_at": _iso(expiry),
            "ai_stop_loss": sl,
            "ai_take_profit_1": tp1,
            "copyable_trader_entries_in_signal_window": len(matched),
            "same_direction_entries": len(aligned),
            "opposite_direction_entries": len(contradicted),
            "trader_entries_while_ai_waited": len(wait_entries),
            "copyable_trader_positions_already_open_at_signal_time": len(active_at_signal),
            "matched_trades": match_rows,
            "status": (
                "NO_TRADER_ENTRY_IN_SIGNAL_WINDOW" if not matched
                else "WAIT_WITH_TRADER_ACTIVITY" if decision == "WAIT"
                else "DIRECTION_ALIGNED" if aligned and not contradicted
                else "DIRECTION_CONTRADICTED" if contradicted and not aligned
                else "MIXED_TRADER_DIRECTIONS"
            ),
        })

    matched_directional = [
        row for row in signal_comparisons
        if row["decision"] in {"LONG", "SHORT"} and row["copyable_trader_entries_in_signal_window"] > 0
    ]
    directional_entries = sum(row["copyable_trader_entries_in_signal_window"] for row in matched_directional)
    aligned_entries = sum(row["same_direction_entries"] for row in matched_directional)
    contradicted_entries = sum(row["opposite_direction_entries"] for row in matched_directional)
    wait_matched = [
        trade
        for signal in signals
        if str(signal.get("decision") or "").upper() == "WAIT"
        for trade in trade_matches_by_signal.get(signal.get("analysis_id"), [])
    ]
    explicit_tpsl_count = sum(1 for item in trades if item["explicit_tpsl_available"])
    closed_copyable = [item for item in copyable_trades if item["status"] == "CLOSED"]
    signal_direction_counts = {
        side: sum(1 for item in signals if str(item.get("decision") or "").upper() == side)
        for side in ("LONG", "SHORT", "WAIT")
    }

    return {
        "schema_version": "1.0",
        "generated_at": generated_at,
        "symbol": "BTC-USDT",
        "methodology": {
            "comparison_scope": "Selected top traders only; BTCUSDT trades only",
            "copyable_benchmark": f"Leverage known and between 1x and {MAX_COPY_LEVERAGE:g}x",
            "actionable_signal_window": "LIMIT: until explicit entry expiry; MARKET: 10 minutes after analysis",
            "wait_window_hours": WAIT_COMPARISON_HOURS,
            "matching": "Each trader entry is assigned to the latest preceding AI analysis whose entry window is still valid; WAIT activity is descriptive, not counted as a failed signal",
            "entry_difference": "Trader entry price versus AI planned entry price, percentage; only when both exist",
            "exit_comparison": "Reports observed trader close price and distance to AI TP1/SL; does not infer that either level triggered",
            "tpsl_rule": "Only explicit TP/SL fields count; close price alone is not proof of a TP/SL order",
            "partial_history_warning": "Trader history is an incremental partial sample; absence of a match is not proof that no trade occurred",
            "read_only": True,
        },
        "source_coverage": {
            "ai_analyses_available": len(signals),
            "ai_signal_counts": signal_direction_counts,
            "selected_traders_available": selected_count,
            "selected_traders_with_analytics": sum(
                1 for item in trader_coverage if item["history_rows_stored"] > 0
            ),
            "trader_coverage": trader_coverage,
        },
        "trader_btc_activity": {
            "btc_trades_observed": len(trades),
            "closed_btc_trades_observed": sum(1 for item in trades if item["status"] == "CLOSED"),
            "open_btc_positions_observed": sum(1 for item in trades if item["status"] == "OPEN"),
            "copyable_leverage_trades": len(copyable_trades),
            "above_10x_trades_excluded_from_copyable_benchmark": len(high_leverage_trades),
            "unknown_leverage_trades_excluded_from_copyable_benchmark": len(unknown_leverage_trades),
            "explicit_trader_tpsl_records": explicit_tpsl_count,
            "direction_statistics": side_stats,
            "closed_copyable_trade_gross_pnl": sum(
                item["gross_pnl"] for item in closed_copyable if item["gross_pnl"] is not None
            ),
        },
        "ai_signal_comparison": {
            "actionable_signal_count": signal_direction_counts["LONG"] + signal_direction_counts["SHORT"],
            "wait_signal_count": signal_direction_counts["WAIT"],
            "signals_with_copyable_trader_activity": sum(
                1 for row in signal_comparisons if row["copyable_trader_entries_in_signal_window"] > 0
            ),
            "matched_directional_trader_entries": directional_entries,
            "same_direction_entries": aligned_entries,
            "opposite_direction_entries": contradicted_entries,
            "direction_agreement_rate_pct": (
                aligned_entries / directional_entries * 100.0 if directional_entries else None
            ),
            "trader_entries_during_ai_wait_windows": len(wait_matched),
            "signal_details": signal_comparisons,
        },
        "conclusions": [
            "No directional agreement rate is reported when no copyable trader entry overlaps an actionable AI signal window.",
            "WAIT observations are not treated as incorrect signals; trader activity during WAIT is flagged for review.",
            "Trader TP/SL usage is unknown unless explicit TP/SL fields are present in the source records.",
            "All trader history coverage is partial unless the provider confirms complete pagination.",
        ],
    }


def render_markdown(report):
    activity = report["trader_btc_activity"]
    comparison = report["ai_signal_comparison"]
    lines = [
        "# BTC AI Signal vs Top-Trader Alignment",
        "",
        f"- Generated: {report['generated_at']}",
        f"- AI analyses: {report['source_coverage']['ai_analyses_available']}",
        f"- Selected traders: {report['source_coverage']['selected_traders_available']}",
        f"- BTC trades observed: {activity['btc_trades_observed']}",
        f"- Copyable-leverage BTC trades: {activity['copyable_leverage_trades']}",
        f"- Above-10x trades excluded: {activity['above_10x_trades_excluded_from_copyable_benchmark']}",
        f"- Explicit trader TP/SL records: {activity['explicit_trader_tpsl_records']}",
        "",
        "## Direction and timing",
        "",
        f"- Actionable AI signals: {comparison['actionable_signal_count']}",
        f"- WAIT analyses: {comparison['wait_signal_count']}",
        f"- Matched directional trader entries: {comparison['matched_directional_trader_entries']}",
        f"- Same direction: {comparison['same_direction_entries']}",
        f"- Opposite direction: {comparison['opposite_direction_entries']}",
        f"- Direction agreement: {comparison['direction_agreement_rate_pct'] if comparison['direction_agreement_rate_pct'] is not None else 'INSUFFICIENT_OVERLAP'}",
        f"- Trader entries during AI WAIT windows: {comparison['trader_entries_during_ai_wait_windows']}",
        "",
        "## Signal-by-signal results",
        "",
        "| Time (UTC) | AI decision | AI entry | Matched trader entries | Same direction | Opposite | Status |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for item in comparison["signal_details"]:
        lines.append(
            f"| {item['generated_at']} | {item['decision']} | "
            f"{item['ai_entry_price'] if item['ai_entry_price'] is not None else '—'} | "
            f"{item['copyable_trader_entries_in_signal_window']} | "
            f"{item['same_direction_entries']} | {item['opposite_direction_entries']} | {item['status']} |"
        )
    lines.extend([
        "",
        "## Interpretation limits",
        "",
        "- Trader history is a partial incremental sample; missing matches do not prove no trade occurred.",
        "- Above-10x trades are excluded from the copyable benchmark but remain visible in aggregate coverage counts.",
        "- A trader's close price is not proof of a TP/SL order. Explicit TP/SL fields are required.",
        "- No signal or trader-selection rules are modified by this report.",
        "",
    ])
    return "\n".join(lines)


def main():
    report = build_alignment_report(
        _load_json(SIGNAL_HISTORY_FILE),
        _load_json(ANALYTICS_FILE),
        _load_json(TRADER_STATE_FILE),
    )
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "trader_signal_alignment.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    (OUTPUT_DIR / "trader_signal_alignment.md").write_text(
        render_markdown(report) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "status": "ok",
        "report_json": str(OUTPUT_DIR / "trader_signal_alignment.json"),
        "report_markdown": str(OUTPUT_DIR / "trader_signal_alignment.md"),
        "ai_analyses": report["source_coverage"]["ai_analyses_available"],
        "btc_trades_observed": report["trader_btc_activity"]["btc_trades_observed"],
        "copyable_btc_trades": report["trader_btc_activity"]["copyable_leverage_trades"],
        "matched_directional_entries": report["ai_signal_comparison"]["matched_directional_trader_entries"],
        "explicit_trader_tpsl_records": report["trader_btc_activity"]["explicit_trader_tpsl_records"],
        "read_only": True,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
