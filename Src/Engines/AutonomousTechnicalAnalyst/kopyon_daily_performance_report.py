"""Daily, read-only performance summary for the Kopyon Top-10 Paper Trading watcher."""
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

WATCH_REPORT_PATH = Path("Data/Reports/KopyonTop10Watcher/kopyon_top10_position_watch.json")
LEDGER_PATH = Path("Data/Signals/KopyonPaperTradingLedger.json")
OUTPUT_DIR = Path("Data/Reports/KopyonTop10Watcher")


def _parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _trade_group_key(trade):
    return (str(trade.get("source") or "unknown"), str(trade.get("trader_id") or "unknown"))


def build_daily_performance_report(watch_report, ledger):
    """Build a deterministic UTC-day report without changing trading state."""
    generated_at = _parse_time(watch_report.get("generated_at")) or datetime.now(timezone.utc)
    report_date = generated_at.date().isoformat()
    trades = ledger.get("trades") or []
    grouped = defaultdict(list)
    for trade in trades:
        grouped[_trade_group_key(trade)].append(trade)

    trader_snapshots = {
        (str(item.get("source") or "unknown"), str(item.get("trader_id") or "unknown")): item
        for item in watch_report.get("traders") or []
    }
    all_keys = list(dict.fromkeys(list(trader_snapshots) + list(grouped)))
    traders = []
    total_opened = 0
    total_closed = 0
    total_realized_today = 0.0
    total_open_unrealized = 0.0

    for source, trader_id in all_keys:
        snapshot = trader_snapshots.get((source, trader_id), {})
        trader_trades = grouped.get((source, trader_id), [])
        opened_today = [
            trade for trade in trader_trades
            if (_parse_time(trade.get("opened_at")) and _parse_time(trade.get("opened_at")).date().isoformat() == report_date)
        ]
        closed_today = [
            trade for trade in trader_trades
            if (_parse_time(trade.get("closed_at")) and _parse_time(trade.get("closed_at")).date().isoformat() == report_date)
        ]
        open_trades = [trade for trade in trader_trades if trade.get("status") == "OPEN"]
        closed_trades = [trade for trade in trader_trades if str(trade.get("status") or "").startswith("CLOSED_")]
        realized_today = sum(float(trade.get("realized_pnl_usdt_gross") or 0) for trade in closed_today)
        unrealized = sum(
            float(trade.get("margin_usdt") or 0) * float(trade.get("last_roi_percent") or 0) / 100.0
            for trade in open_trades
        )
        wins = sum(1 for trade in closed_trades if float(trade.get("realized_pnl_usdt_gross") or 0) > 0)
        losses = sum(1 for trade in closed_trades if float(trade.get("realized_pnl_usdt_gross") or 0) < 0)
        positions = snapshot.get("positions") or []
        blockers = Counter(
            reason
            for position in positions
            for reason in (position.get("rejection_reasons") or [])
        )
        alerts = snapshot.get("alerts") or []
        total_opened += len(opened_today)
        total_closed += len(closed_today)
        total_realized_today += realized_today
        total_open_unrealized += unrealized
        traders.append({
            "source": source,
            "trader_id": trader_id,
            "name": snapshot.get("name") or next((t.get("trader_name") for t in trader_trades if t.get("trader_name")), trader_id),
            "rank": snapshot.get("rank"),
            "tier": snapshot.get("tier"),
            "snapshot_status": snapshot.get("snapshot_status", "NOT_IN_LATEST_SNAPSHOT"),
            "source_open_positions": snapshot.get("open_position_count"),
            "entry_candidates": sum(1 for position in positions if position.get("entry_candidate")),
            "loss_alert_count": len(alerts),
            "paper_trades_total": len(trader_trades),
            "paper_trades_open": len(open_trades),
            "paper_trades_closed": len(closed_trades),
            "paper_wins": wins,
            "paper_losses": losses,
            "paper_win_rate_percent": (wins / len(closed_trades) * 100.0) if closed_trades else None,
            "paper_realized_pnl_usdt_gross_all_time": sum(float(t.get("realized_pnl_usdt_gross") or 0) for t in closed_trades),
            "paper_realized_pnl_usdt_gross_today": realized_today,
            "paper_unrealized_pnl_usdt_gross": unrealized,
            "paper_opened_today": len(opened_today),
            "paper_closed_today": len(closed_today),
            "paper_open_positions": [
                {
                    "symbol": trade.get("symbol"),
                    "side": trade.get("side"),
                    "leverage": trade.get("leverage"),
                    "entry_price": trade.get("entry_price"),
                    "last_price": trade.get("last_price"),
                    "roi_percent": trade.get("last_roi_percent"),
                    "unrealized_pnl_usdt_gross": float(trade.get("margin_usdt") or 0) * float(trade.get("last_roi_percent") or 0) / 100.0,
                    "opened_at": trade.get("opened_at"),
                }
                for trade in open_trades
            ],
            "paper_closed_today_details": [
                {
                    "symbol": trade.get("symbol"),
                    "side": trade.get("side"),
                    "leverage": trade.get("leverage"),
                    "entry_price": trade.get("entry_price"),
                    "exit_price": trade.get("exit_price"),
                    "realized_pnl_usdt_gross": float(trade.get("realized_pnl_usdt_gross") or 0),
                    "opened_at": trade.get("opened_at"),
                    "closed_at": trade.get("closed_at"),
                    "status": trade.get("status"),
                }
                for trade in closed_today
            ],
            "entry_blockers": dict(blockers),
            "alerts": alerts,
        })

    summary = watch_report.get("summary") or {}
    entry_candidates = int(summary.get("entry_candidates") or 0)
    if entry_candidates:
        signal_status = "ENTRY_CANDIDATES_AVAILABLE"
        signal_explanation = "At least one source position passed the existing Paper Trading entry policy."
    elif summary.get("api_errors"):
        signal_status = "NO_ENTRY_CANDIDATES_API_ERRORS"
        signal_explanation = "No eligible source position was found, and one or more trader snapshots failed. The scan is incomplete."
    elif summary.get("hidden_traders"):
        signal_status = "NO_ENTRY_CANDIDATES_VISIBILITY_LIMITED"
        signal_explanation = "No eligible source position was found; some trader portfolios were hidden, so absence of a candidate is not proof that no positions exist."
    else:
        signal_status = "NO_ENTRY_CANDIDATES_IN_VISIBLE_POSITIONS"
        signal_explanation = "The visible positions did not pass the existing entry policy. No entry threshold was changed by this report."

    return {
        "version": 1,
        "report_date_utc": report_date,
        "generated_at": generated_at.isoformat(),
        "source_watch_report_generated_at": watch_report.get("generated_at"),
        "summary": {
            "selected_traders": watch_report.get("selected_trader_count", len(watch_report.get("traders") or [])),
            "visible_traders": summary.get("visible_traders", 0),
            "hidden_traders": summary.get("hidden_traders", 0),
            "api_errors": summary.get("api_errors", 0),
            "source_open_positions": summary.get("open_positions", 0),
            "entry_candidates": entry_candidates,
            "signal_status": signal_status,
            "signal_explanation": signal_explanation,
            "paper_trades_opened_today": total_opened,
            "paper_trades_closed_today": total_closed,
            "paper_realized_pnl_usdt_gross_today": total_realized_today,
            "paper_open_unrealized_pnl_usdt_gross": total_open_unrealized,
            "paper_trading_is_simulated": True,
            "real_exchange_orders_placed": False,
        },
        "traders": traders,
    }


def build_markdown_report(report):
    summary = report["summary"]
    lines = [
        f"# Kopyon Daily Performance — {report['report_date_utc']} UTC",
        "",
        f"- Watch snapshot: {report.get('source_watch_report_generated_at')}",
        f"- Traders selected: {summary['selected_traders']}",
        f"- Visible / hidden / API errors: {summary['visible_traders']} / {summary['hidden_traders']} / {summary['api_errors']}",
        f"- Source open positions: {summary['source_open_positions']}",
        f"- Entry candidates: {summary['entry_candidates']}",
        f"- Entry status: **{summary['signal_status']}**",
        f"- Diagnosis: {summary['signal_explanation']}",
        "",
        "## Paper Trading — daily activity",
        "",
        f"- Opened today: {summary['paper_trades_opened_today']}",
        f"- Closed today: {summary['paper_trades_closed_today']}",
        f"- Realized gross PnL today: {summary['paper_realized_pnl_usdt_gross_today']:.4f} USDT",
        f"- Open-position unrealized gross PnL: {summary['paper_open_unrealized_pnl_usdt_gross']:.4f} USDT",
        "- PnL excludes fees and funding; open PnL is unrealized, not realized.",
        "",
        "## Trader breakdown",
        "",
        "| Rank | Trader | Source | Snapshot | Source positions | Entry candidates | Paper open | Paper closed | Realized gross PnL all-time |",
        "|---:|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for trader in report["traders"]:
        rank = trader.get("rank") if trader.get("rank") is not None else "-"
        pnl = trader["paper_realized_pnl_usdt_gross_all_time"]
        lines.append(
            f"| {rank} | {trader['name']} | {trader['source']} | {trader['snapshot_status']} | "
            f"{trader.get('source_open_positions') if trader.get('source_open_positions') is not None else '-'} | "
            f"{trader['entry_candidates']} | {trader['paper_trades_open']} | {trader['paper_trades_closed']} | {pnl:.4f} |"
        )
        for position in trader["paper_open_positions"]:
            lines.append(
                f"  - OPEN: {position.get('symbol')} {position.get('side')} at {position.get('entry_price')} "
                f"(last {position.get('last_price')}), {position.get('leverage')}x, "
                f"ROI {position.get('roi_percent')}%, unrealized {position.get('unrealized_pnl_usdt_gross'):.4f} USDT"
            )
        if trader["entry_blockers"]:
            blocker_text = ", ".join(f"{key}: {value}" for key, value in sorted(trader["entry_blockers"].items()))
            lines.append(f"  - Entry blockers: {blocker_text}")
        for alert in trader["alerts"]:
            lines.append(
                f"  - SOURCE LOSS ALERT: {alert.get('symbol')} {alert.get('side')} "
                f"ROI {alert.get('roi_percent')}% at {alert.get('leverage')}x"
            )
    lines.extend([
        "",
        "## Interpretation and safety",
        "",
        "- This report observes the Kopyon copy-trader Paper Trading system only.",
        "- It does not generate, suppress, or modify technical-analysis LONG/SHORT signals.",
        "- No-entry status is accompanied by visibility/API diagnostics; hidden portfolios are not treated as empty portfolios.",
        "- No real exchange orders are placed. All reported Paper Trading PnL is gross before fees and funding.",
    ])
    return "\n".join(lines) + "\n"


def main():
    if not WATCH_REPORT_PATH.exists():
        raise FileNotFoundError(f"Watcher report not found: {WATCH_REPORT_PATH}")
    if not LEDGER_PATH.exists():
        raise FileNotFoundError(f"Paper Trading ledger not found: {LEDGER_PATH}")
    watch_report = json.loads(WATCH_REPORT_PATH.read_text(encoding="utf-8"))
    ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    report = build_daily_performance_report(watch_report, ledger)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "kopyon_daily_performance.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (OUTPUT_DIR / "kopyon_daily_performance.md").write_text(
        build_markdown_report(report), encoding="utf-8"
    )
    print(build_markdown_report(report))


if __name__ == "__main__":
    main()
