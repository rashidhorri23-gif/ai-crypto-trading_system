"""Low-frequency, read-only position watcher for selected Kopyon traders."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_multi_source_audit import (
    DEFAULT_MAX_API_REQUESTS,
    KopyonAuditClient,
    _as_number,
    _is_supported_crypto_usdt_symbol,
)

WATCHLIST_PATH = Path(os.getenv("KOPYON_TOP10_WATCHLIST_PATH", "Data/Signals/KopyonMultiSourceWatchlist.json"))
OUTPUT_DIR = Path(os.getenv("KOPYON_TOP10_WATCHER_OUTPUT_DIR", "Data/Reports/KopyonTop10Watcher"))
DEFAULT_WATCHER_MAX_REQUESTS = 10


def evaluate_open_position(position, tier):
    """Classify one live open position without creating a Paper Trade."""
    leverage = _as_number(position.get("leverage"))
    roi = _as_number(position.get("roi"))
    size = _as_number(position.get("size"))
    mark_price = _as_number(position.get("markPrice"))
    reasons = []
    alert = None

    if roi is not None and roi < 0:
        alert = {
            "status": "OPEN_POSITION_IN_LOSS",
            "symbol": position.get("symbol"),
            "side": position.get("side"),
            "leverage": leverage,
            "roi_percent": roi * 100.0,
            "unrealized_pnl": position.get("unrealizedPnl"),
            "pnl_currency": position.get("pnlCurrency"),
        }
        reasons.append("negative_roi_alert_only")
    if leverage is None or leverage <= 0:
        reasons.append("leverage_missing_or_invalid")
    elif leverage > 10:
        reasons.append("leverage_above_10x")
    if str(position.get("pnlCurrency") or "").upper() != "USDT":
        reasons.append("pnl_currency_not_usdt")
    if not _is_supported_crypto_usdt_symbol(position.get("symbol")):
        reasons.append("non_crypto_or_unsupported_symbol")
    if roi is None:
        reasons.append("roi_missing")
    elif roi == 0:
        reasons.append("roi_not_positive")
    elif roi >= 0.20:
        reasons.append("roi_at_or_above_20_percent")
    if size is None or size <= 0:
        reasons.append("position_size_not_positive")
    if mark_price is None or mark_price <= 0:
        reasons.append("mark_price_missing_or_invalid")
    if tier != "A":
        reasons.append("tier_b_watchlist_only")

    eligible = not reasons
    return {
        "status": "ENTRY_CANDIDATE" if eligible else "OPEN_POSITION_IN_LOSS" if alert else "OPEN_POSITION_NOT_ELIGIBLE",
        "entry_candidate": eligible,
        "symbol": position.get("symbol"),
        "side": position.get("side"),
        "leverage": leverage,
        "roi_percent": roi * 100.0 if roi is not None else None,
        "unrealized_pnl": position.get("unrealizedPnl"),
        "pnl_currency": position.get("pnlCurrency"),
        "mark_price": mark_price,
        "size": size,
        "position_id": position.get("positionId"),
        "opened_at": position.get("openedAt"),
        "alert": alert,
        "rejection_reasons": sorted(set(reasons)),
    }


def run_top10_watcher(client, watchlist, observed_at=None):
    """Poll no more than ten selected traders, using one request per trader."""
    observed_at = observed_at or datetime.now(timezone.utc)
    candidates = watchlist.get("candidates") or []
    if len(candidates) > 10:
        raise ValueError("Top-ten watchlist contains more than ten traders")

    results = []
    for candidate in candidates:
        source = candidate.get("source")
        trader_id = str(candidate.get("trader_id") or "").strip()
        item = {
            "candidate_id": candidate.get("candidate_id"),
            "source": source,
            "trader_id": trader_id,
            "name": candidate.get("name"),
            "tier": candidate.get("tier"),
            "rank": candidate.get("rank"),
            "snapshot_status": "UNKNOWN",
            "positions": [],
            "alerts": [],
        }
        if not source or not trader_id:
            item["snapshot_status"] = "INVALID_WATCHLIST_ROW"
            results.append(item)
            continue
        try:
            data = client.get(source, "openPositions", {"traderId": trader_id})
        except Exception as error:
            item["snapshot_status"] = "API_ERROR"
            item["error"] = f"{type(error).__name__}: {error}"
            results.append(item)
            continue
        if data.get("hidden") is True or data.get("positionsHidden") is True:
            item["snapshot_status"] = "PORTFOLIO_HIDDEN"
            item["hidden_position_count"] = data.get("hiddenPositions")
            results.append(item)
            continue
        positions = data.get("positions") or []
        item["snapshot_status"] = "VISIBLE"
        item["open_position_count"] = len(positions)
        for position in positions:
            evaluated = evaluate_open_position(position, candidate.get("tier"))
            item["positions"].append(evaluated)
            if evaluated.get("alert"):
                item["alerts"].append(evaluated["alert"])
        results.append(item)

    return {
        "version": 1,
        "generated_at": observed_at.astimezone(timezone.utc).isoformat(),
        "watchlist_generated_at": watchlist.get("generated_at"),
        "selected_trader_count": len(candidates),
        "api_request_count": getattr(client, "request_count", None),
        "api_request_limit": getattr(client, "max_requests", DEFAULT_WATCHER_MAX_REQUESTS),
        "api_budget_exhausted": getattr(client, "budget_exhausted", False),
        "summary": {
            "visible_traders": sum(1 for item in results if item["snapshot_status"] == "VISIBLE"),
            "hidden_traders": sum(1 for item in results if item["snapshot_status"] == "PORTFOLIO_HIDDEN"),
            "api_errors": sum(1 for item in results if item["snapshot_status"] == "API_ERROR"),
            "open_positions": sum(item.get("open_position_count", 0) for item in results),
            "entry_candidates": sum(1 for item in results for position in item["positions"] if position.get("entry_candidate")),
            "loss_alerts": sum(len(item["alerts"]) for item in results),
        },
        "safety": {
            "read_only": True,
            "paper_trades_opened": 0,
            "paper_trades_closed": 0,
            "paper_trading_state_modified": False,
            "real_exchange_orders_placed": False,
            "tier_b_can_open_paper_trade": False,
        },
        "traders": results,
    }


def build_markdown_report(report):
    lines = [
        "# Kopyon Top-10 Position Watch",
        "",
        f"- Generated at: {report['generated_at']}",
        f"- Selected traders: {report['selected_trader_count']}",
        f"- API requests: {report.get('api_request_count')}/{report.get('api_request_limit')}",
        f"- API budget exhausted: {report.get('api_budget_exhausted')}",
        "- Mode: read-only snapshot; no Paper Trade state changes and no exchange orders.",
        "",
        "| Rank | Trader | Source | Tier | Snapshot | Open positions | Entry candidates | Loss alerts |",
        "|---:|---|---|:---:|---|---:|---:|---:|",
    ]
    for trader in report["traders"]:
        entry_count = sum(1 for item in trader["positions"] if item.get("entry_candidate"))
        lines.append(
            f"| {trader.get('rank') or '-'} | {trader.get('name') or trader.get('trader_id')} | "
            f"{trader.get('source')} | {trader.get('tier')} | {trader.get('snapshot_status')} | "
            f"{trader.get('open_position_count', 0)} | {entry_count} | {len(trader['alerts'])} |"
        )
        for alert in trader["alerts"]:
            lines.append(
                f"  - LOSS ALERT: {alert.get('symbol')} {alert.get('side')} "
                f"ROI {alert.get('roi_percent')}% at {alert.get('leverage')}x"
            )
    lines.extend(["", "## Safety", "", "- Paper trades opened: 0", "- Paper trades closed: 0",
                  "- Existing Paper Trading ledgers modified: no", "- Real exchange orders: none"])
    return "\n".join(lines) + "\n"


def main():
    api_key = os.getenv("KOPYON_API_KEY")
    if not api_key:
        raise RuntimeError("KOPYON_API_KEY is required")
    max_requests = int(os.getenv("KOPYON_WATCHER_MAX_REQUESTS", str(DEFAULT_WATCHER_MAX_REQUESTS)))
    if max_requests < 1 or max_requests > 10:
        raise ValueError("Watcher request cap must be between 1 and 10")
    if not WATCHLIST_PATH.exists():
        raise FileNotFoundError(f"Top-ten watchlist not found: {WATCHLIST_PATH}")
    watchlist = json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
    client = KopyonAuditClient(api_key, max_requests=max_requests)
    report = run_top10_watcher(client, watchlist)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "kopyon_top10_position_watch.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (OUTPUT_DIR / "kopyon_top10_position_watch.md").write_text(build_markdown_report(report), encoding="utf-8")
    print(build_markdown_report(report))


if __name__ == "__main__":
    main()
