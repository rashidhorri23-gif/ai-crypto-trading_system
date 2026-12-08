"""Read-only collector for the latest Kopyon trader position-history rows."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_multi_source_audit import (
    KopyonAuditClient,
)

WATCHLIST_PATH = Path(os.getenv("KOPYON_TOP10_WATCHLIST_PATH", "Data/Signals/KopyonMultiSourceWatchlist.json"))
LEDGER_PATH = Path(os.getenv("KOPYON_TRADER_ACTIVITY_LEDGER_PATH", "Data/Signals/KopyonTraderActivityLedger.json"))
OUTPUT_DIR = Path(os.getenv("KOPYON_TOP10_WATCHER_OUTPUT_DIR", "Data/Reports/KopyonTop10Watcher"))
DEFAULT_MAX_REQUESTS = 10
HISTORY_ROWS = 20


def _now_utc(value=None):
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _timestamp_seconds(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except ValueError:
            return None


def _event_key(source, trader_id, row):
    position_id = str(row.get("positionId") or row.get("id") or "").strip()
    if position_id:
        identity = f"id:{position_id}"
    else:
        identity = "fallback:{}:{}:{}".format(
            str(row.get("symbol") or "").upper(),
            str(row.get("side") or "").upper(),
            str(row.get("openedAt") or row.get("createdAt") or ""),
        )
    return f"{source}:{trader_id}:{identity}"


def _new_ledger():
    return {"version": 1, "last_poll_at": None, "events": []}


def collect_trader_activity(client, watchlist, ledger=None, observed_at=None):
    """Fetch one latest history page per selected trader and deduplicate by position."""
    observed_at = _now_utc(observed_at)
    ledger = ledger if ledger is not None else _new_ledger()
    ledger.setdefault("events", [])
    previous_poll = ledger.get("last_poll_at")
    previous_poll_seconds = _timestamp_seconds(previous_poll)
    index = {item.get("event_key"): item for item in ledger["events"]}
    traders = []
    new_event_count = 0
    updated_event_count = 0

    candidates = watchlist.get("candidates") or []
    if len(candidates) > 10:
        raise ValueError("Top-ten watchlist contains more than ten traders")

    for candidate in candidates:
        source = candidate.get("source")
        trader_id = str(candidate.get("trader_id") or "").strip()
        item = {
            "source": source,
            "trader_id": trader_id,
            "name": candidate.get("name"),
            "rank": candidate.get("rank"),
            "history_status": "UNKNOWN",
            "rows_fetched": 0,
            "new_events": 0,
            "updated_events": 0,
            "events": [],
        }
        if not source or not trader_id:
            item["history_status"] = "INVALID_WATCHLIST_ROW"
            traders.append(item)
            continue
        try:
            data = client.get(source, "positionHistory", {
                "traderId": trader_id,
                "rows": HISTORY_ROWS,
            })
        except Exception as error:
            item["history_status"] = "API_ERROR"
            item["error"] = f"{type(error).__name__}: {error}"
            traders.append(item)
            continue

        if data.get("hidden") is True or data.get("positionsHidden") is True:
            item["history_status"] = "HISTORY_HIDDEN"
            item["hidden_row_count"] = data.get("hiddenPositions")
            traders.append(item)
            continue

        rows = data.get("positions") or []
        item["history_status"] = "VISIBLE"
        item["rows_fetched"] = len(rows)
        item["next_cursor_available"] = bool(data.get("nextCursor"))
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = _event_key(source, trader_id, row)
            existing = index.get(key)
            normalized = {
                "event_key": key,
                "source": source,
                "trader_id": trader_id,
                "trader_name": candidate.get("name"),
                "position_id": row.get("positionId") or row.get("id"),
                "symbol": row.get("symbol"),
                "side": row.get("side"),
                "status": row.get("status"),
                "leverage": row.get("leverage"),
                "entry_price": row.get("entryPrice"),
                "close_price": row.get("closePrice"),
                "opened_at": row.get("openedAt"),
                "closed_at": row.get("closedAt"),
                "pnl": row.get("netPnl") if row.get("netPnl") is not None else row.get("grossPnl"),
                "pnl_basis": "net" if row.get("netPnl") is not None else "gross" if row.get("grossPnl") is not None else None,
                "pnl_currency": row.get("pnlCurrency"),
                "size": row.get("size"),
                "closed_volume": row.get("closedVolume"),
                "raw": row,
            }
            if existing is None:
                activity_time = row.get("closedAt") or row.get("openedAt") or row.get("createdAt")
                activity_seconds = _timestamp_seconds(activity_time)
                is_new = (
                    previous_poll_seconds is not None
                    and activity_seconds is not None
                    and activity_seconds >= previous_poll_seconds
                )
                normalized["first_seen_at"] = observed_at.isoformat()
                normalized["last_seen_at"] = observed_at.isoformat()
                normalized["new_since_tracking_started"] = is_new
                normalized["snapshot_count"] = 1
                ledger["events"].append(normalized)
                index[key] = normalized
                item["new_events"] += int(is_new)
                new_event_count += int(is_new)
            else:
                changed = any(existing.get(field) != normalized.get(field) for field in (
                    "status", "close_price", "closed_at", "pnl", "pnl_basis", "closed_volume"
                ))
                existing.update(normalized)
                existing["first_seen_at"] = existing.get("first_seen_at") or observed_at.isoformat()
                existing["last_seen_at"] = observed_at.isoformat()
                existing["snapshot_count"] = int(existing.get("snapshot_count") or 0) + 1
                if changed:
                    existing["updated_at"] = observed_at.isoformat()
                    item["updated_events"] += 1
                    updated_event_count += 1
            item["events"].append(index[key])

        traders.append(item)

    ledger["last_poll_at"] = observed_at.isoformat()
    summary = {
        "selected_traders": len(candidates),
        "visible_histories": sum(item["history_status"] == "VISIBLE" for item in traders),
        "hidden_histories": sum(item["history_status"] == "HISTORY_HIDDEN" for item in traders),
        "api_errors": sum(item["history_status"] == "API_ERROR" for item in traders),
        "rows_fetched": sum(item["rows_fetched"] for item in traders),
        "new_events_since_previous_poll": new_event_count,
        "updated_events": updated_event_count,
        "tracked_unique_positions": len(ledger["events"]),
    }
    report = {
        "version": 1,
        "generated_at": observed_at.isoformat(),
        "history_rows_per_trader": HISTORY_ROWS,
        "api_request_count": getattr(client, "request_count", None),
        "api_request_limit": getattr(client, "max_requests", DEFAULT_MAX_REQUESTS),
        "summary": summary,
        "traders": traders,
        "safety": {
            "read_only": True,
            "separate_from_paper_trading_ledger": True,
            "real_exchange_orders_placed": False,
            "history_is_latest_page_only": True,
        },
    }
    return report, ledger


def build_markdown_report(report):
    summary = report["summary"]
    lines = [
        "# Kopyon Top-10 Trader Activity History",
        "",
        f"- Generated: {report['generated_at']}",
        f"- API requests: {report.get('api_request_count')}/{report.get('api_request_limit')}",
        f"- Latest history page: up to {report['history_rows_per_trader']} rows per trader",
        f"- Visible / hidden / API errors: {summary['visible_histories']} / {summary['hidden_histories']} / {summary['api_errors']}",
        f"- Rows fetched: {summary['rows_fetched']}",
        f"- New positions since previous poll: {summary['new_events_since_previous_poll']}",
        f"- Updated position records: {summary['updated_events']}",
        f"- Unique positions tracked: {summary['tracked_unique_positions']}",
        "",
        "| Rank | Trader | Source | History | Rows | New | Updated |",
        "|---:|---|---|---|---:|---:|---:|",
    ]
    for trader in report["traders"]:
        lines.append(
            f"| {trader.get('rank') or '-'} | {trader.get('name') or trader.get('trader_id')} | "
            f"{trader.get('source')} | {trader['history_status']} | {trader['rows_fetched']} | "
            f"{trader['new_events']} | {trader['updated_events']} |"
        )
        for event in trader["events"]:
            lines.append(
                f"  - {event.get('symbol')} {event.get('side')} — {event.get('status')}; "
                f"entry={event.get('entry_price')}; close={event.get('close_price')}; "
                f"PnL={event.get('pnl')} {event.get('pnl_currency')} ({event.get('pnl_basis')})"
            )
        if trader.get("error"):
            lines.append(f"  - API error: {trader['error']}")
    lines.extend([
        "",
        "## Limitations and safety",
        "",
        "- This is trader-reported position history, not a guaranteed real-time exchange feed.",
        "- Only the latest API page (up to 20 rows per trader) is polled; older pages are not backfilled by this hourly collector.",
        "- Hidden portfolios and API failures are reported explicitly and are not treated as having no trades.",
        "- This history ledger is separate from simulated Paper Trading results.",
        "- Read-only API access; no real exchange orders are placed.",
    ])
    return "\n".join(lines) + "\n"


def history_poll_due(last_poll_at, now=None, interval_hours=24):
    """Limit history polling frequency so it does not duplicate the hourly position poll."""
    now = _now_utc(now)
    previous = _timestamp_seconds(last_poll_at)
    if previous is None:
        return True
    return (now.timestamp() - previous) >= float(interval_hours) * 3600.0


def main():
    api_key = os.getenv("KOPYON_API_KEY")
    if not api_key:
        raise RuntimeError("KOPYON_API_KEY is required")
    max_requests = int(os.getenv("KOPYON_ACTIVITY_MAX_REQUESTS", str(DEFAULT_MAX_REQUESTS)))
    if max_requests < 1 or max_requests > 10:
        raise ValueError("Activity request cap must be between 1 and 10")
    interval_hours = float(os.getenv("KOPYON_ACTIVITY_POLL_INTERVAL_HOURS", "24"))
    if interval_hours < 1:
        raise ValueError("Activity poll interval must be at least one hour")
    if not WATCHLIST_PATH.exists():
        raise FileNotFoundError(f"Top-ten watchlist not found: {WATCHLIST_PATH}")
    watchlist = json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
    ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8")) if LEDGER_PATH.exists() else _new_ledger()
    observed_at = _now_utc()
    if not history_poll_due(ledger.get("last_poll_at"), observed_at, interval_hours):
        print(
            "Kopyon history poll skipped: last poll is still within the "
            f"{interval_hours:g}-hour polling interval. No API request was sent."
        )
        return
    client = KopyonAuditClient(api_key, max_requests=max_requests)
    report, ledger = collect_trader_activity(
        client, watchlist, ledger=ledger, observed_at=observed_at
    )
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEDGER_PATH.write_text(json.dumps(ledger, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "kopyon_trader_activity_history.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (OUTPUT_DIR / "kopyon_trader_activity_history.md").write_text(
        build_markdown_report(report), encoding="utf-8"
    )
    print(build_markdown_report(report))


if __name__ == "__main__":
    main()
