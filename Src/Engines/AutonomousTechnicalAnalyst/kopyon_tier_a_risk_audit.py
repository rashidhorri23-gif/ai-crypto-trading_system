"""Build a descriptive, read-only risk audit for deep-validated Tier A traders.

This module does not change candidate eligibility, Watchlist ranking, Paper Trading,
or exchange execution. It reports observable risk flags without inventing a
cross-exchange risk score where comparable account-equity data is unavailable.
"""
import json
from pathlib import Path

DEFAULT_INPUT = Path("Data/Reports/KopyonMultiSourceAudit/kopyon_multi_source_audit.json")
DEFAULT_OUTPUT_DIR = Path("Data/Reports/KopyonMultiSourceAudit")


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def build_risk_audit(report):
    candidates = []
    for source_result in report.get("sources", []):
        for trader in source_result.get("traders", []):
            deep = trader.get("deep_validation") or {}
            metrics = deep.get("metrics") or {}
            assessment = deep.get("reassessed_assessment") or {}
            if assessment.get("tier") != "A":
                continue

            sample = int(metrics.get("valid_closed_trades") or 0)
            pnl = _number(metrics.get("pnl"))
            drawdown = _number(metrics.get("realized_peak_to_trough_drawdown"))
            profit_factor = _number(metrics.get("profit_factor"))
            average_win = _number(metrics.get("average_win"))
            average_loss = _number(metrics.get("average_loss"))
            average_leverage = _number(metrics.get("average_leverage"))
            above_10x_ratio = _number(metrics.get("above_10x_ratio"))
            loss_streak = metrics.get("max_consecutive_losses")
            drawdown_to_profit = (
                drawdown / abs(pnl)
                if drawdown is not None and pnl not in (None, 0)
                else None
            )

            flags = []
            if sample < 50:
                flags.append("sample_below_50_trades")
            if metrics.get("pnl_basis") != "net":
                flags.append("pnl_not_confirmed_net")
            if profit_factor is None:
                flags.append("no_observed_losses_pf_undefined")
            if drawdown_to_profit is not None and drawdown_to_profit > 0.50:
                flags.append("realized_drawdown_over_50pct_of_sample_pnl")
            if average_leverage is not None and average_leverage > 10:
                flags.append("average_leverage_over_10x")
            if above_10x_ratio is not None and above_10x_ratio > 0.10:
                flags.append("over_10pct_trades_above_10x")
            if loss_streak is not None and loss_streak >= 10:
                flags.append("loss_streak_at_least_10")
            if average_win is not None and average_loss is not None and abs(average_loss) > average_win:
                flags.append("average_loss_exceeds_average_win")
            if assessment.get("max_drawdown") is None:
                flags.append("platform_max_drawdown_missing")
            if assessment.get("open_position_alerts"):
                flags.append("open_position_loss_alert")
            if not deep.get("complete") or deep.get("fetch_error"):
                flags.append("deep_history_incomplete_or_error")

            candidates.append({
                "source": source_result.get("source"),
                "source_label": source_result.get("label"),
                "trader_id": trader.get("trader_id"),
                "name": trader.get("name"),
                "tier": "A",
                "sample_size": sample,
                "win_rate": _number(metrics.get("win_rate")),
                "profit_factor": profit_factor,
                "pnl": pnl,
                "pnl_basis": metrics.get("pnl_basis"),
                "pnl_currency": assessment.get("pnl_currency"),
                "average_win": average_win,
                "average_loss": average_loss,
                "expectancy_per_trade": _number(metrics.get("expectancy_per_trade")),
                "realized_drawdown": drawdown,
                "drawdown_to_sample_pnl_ratio": drawdown_to_profit,
                "max_consecutive_losses": loss_streak,
                "average_leverage": average_leverage,
                "trades_above_10x_ratio": above_10x_ratio,
                "platform_max_drawdown": _number(assessment.get("max_drawdown")),
                "portfolio_visible": assessment.get("portfolio_visible"),
                "entry_ready": bool(assessment.get("entry_ready")),
                "open_position_alerts": assessment.get("open_position_alerts") or [],
                "deep_history_complete": bool(deep.get("complete")),
                "deep_history_fetch_error": deep.get("fetch_error"),
                "risk_flags": flags,
                "risk_flag_count": len(flags),
            })

    candidates.sort(key=lambda item: (
        item["risk_flag_count"],
        item["drawdown_to_sample_pnl_ratio"] if item["drawdown_to_sample_pnl_ratio"] is not None else float("inf"),
        -(item["profit_factor"] if item["profit_factor"] is not None else -1.0),
        -item["sample_size"],
        item["source"] or "",
        item["trader_id"] or "",
    ))
    for index, candidate in enumerate(candidates, start=1):
        candidate["review_order"] = index

    return {
        "version": 1,
        "generated_at": report.get("generated_at"),
        "sample_size_per_source": report.get("sample_size"),
        "source_count": report.get("source_count", len(report.get("sources", []))),
        "api_request_count": report.get("api_request_count"),
        "api_request_limit": report.get("api_request_limit"),
        "candidate_count": len(candidates),
        "summary": {
            "entry_ready": sum(1 for item in candidates if item["entry_ready"]),
            "gross_or_mixed_pnl_basis": sum(1 for item in candidates if item["pnl_basis"] != "net"),
            "sample_below_50": sum(1 for item in candidates if item["sample_size"] < 50),
            "undefined_profit_factor": sum(1 for item in candidates if item["profit_factor"] is None),
            "four_or_more_flags": sum(1 for item in candidates if item["risk_flag_count"] >= 4),
            "open_position_loss_alerts": sum(1 for item in candidates if item["open_position_alerts"]),
        },
        "methodology": {
            "descriptive_only": True,
            "no_composite_risk_score": True,
            "review_order_is_not_a_copy_recommendation": True,
            "drawdown_to_sample_pnl_ratio_is_not_calmar": True,
            "realized_drawdown_currency_units_excludes_unrealized_exposure": True,
            "flags": {
                "sample_below_50_trades": "fewer than 50 valid closed trades",
                "pnl_not_confirmed_net": "PnL basis is gross, mixed, or unavailable",
                "no_observed_losses_pf_undefined": "no losing trade in sample; PF is undefined",
                "realized_drawdown_over_50pct_of_sample_pnl": "realized drawdown exceeds 50% of absolute sample PnL",
                "average_leverage_over_10x": "average historical leverage exceeds 10x",
                "over_10pct_trades_above_10x": "more than 10% of sampled trades used leverage above 10x",
                "loss_streak_at_least_10": "maximum consecutive losing trades is at least 10",
                "average_loss_exceeds_average_win": "absolute average loss exceeds average win",
                "platform_max_drawdown_missing": "platform percentage max drawdown is unavailable",
                "open_position_loss_alert": "at least one current open position is in loss",
                "deep_history_incomplete_or_error": "deep-history pagination is incomplete or returned an error",
            },
        },
        "safety": report.get("safety", {}),
        "candidates": candidates,
    }


def build_markdown_report(audit):
    lines = [
        "# Kopyon Tier A Risk Audit",
        "",
        f"- Generated at: {audit.get('generated_at')}",
        f"- Deep-validated Tier A candidates: {audit.get('candidate_count', 0)}",
        f"- API requests: {audit.get('api_request_count')}/{audit.get('api_request_limit')}",
        "- Scope: read-only descriptive risk review; no changes to eligibility, Watchlist ranking, Paper Trading, or exchange orders.",
        "",
        "## Important limitations",
        "",
        "No composite risk score is assigned because comparable account equity, standardized return series, margin usage, and net PnL are not consistently available across exchanges. Review order sorts by observable flag count and then diagnostic metrics; it is not a copy recommendation.",
        "",
        "Realized drawdown is measured in PnL currency units and excludes unrealized exposure. Drawdown divided by sample PnL is a diagnostic ratio, not a Calmar ratio or account-level drawdown percentage. Gross or mixed PnL may overstate performance because fees and funding are not consistently reflected.",
        "",
        "## Summary",
        "",
        "| Metric | Count |",
        "|---|---:|",
    ]
    for key, label in [
        ("entry_ready", "Entry-ready at audit time"),
        ("gross_or_mixed_pnl_basis", "Gross/mixed/unconfirmed-net PnL"),
        ("sample_below_50", "Fewer than 50 valid trades"),
        ("undefined_profit_factor", "No observed losses; PF undefined"),
        ("four_or_more_flags", "Four or more risk/evidence flags"),
        ("open_position_loss_alerts", "Current open-loss alerts"),
    ]:
        lines.append(f"| {label} | {audit.get('summary', {}).get(key, 0)} |")

    lines.extend([
        "",
        "## All Tier A candidates",
        "",
        "| Review order | Trader | Exchange | Trades | WR | PF | PnL basis | Realized DD | DD / PnL | Avg lev. | >10x trades | Loss streak | Flags |",
        "|---:|---|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|",
    ])
    for item in audit.get("candidates", []):
        percent = lambda value: "n/a" if value is None else f"{value * 100:.1f}%"
        number = lambda value: "n/a" if value is None else f"{value:.2f}"
        lines.append(
            f"| {item['review_order']} | {item.get('name')} | {item.get('source_label')} | "
            f"{item.get('sample_size')} | {percent(item.get('win_rate'))} | "
            f"{number(item.get('profit_factor'))} | {item.get('pnl_basis')} | "
            f"{number(item.get('realized_drawdown'))} | "
            f"{percent(item.get('drawdown_to_sample_pnl_ratio'))} | "
            f"{number(item.get('average_leverage'))}x | "
            f"{percent(item.get('trades_above_10x_ratio'))} | "
            f"{item.get('max_consecutive_losses')} | {item.get('risk_flag_count')} |"
        )

    lines.extend(["", "## Candidate-level flags", ""])
    for item in audit.get("candidates", []):
        lines.append(f"### {item.get('name')} — {item.get('source_label')}")
        lines.append(
            f"- PnL: {item.get('pnl')} {item.get('pnl_currency')} ({item.get('pnl_basis')}); "
            f"expectancy/trade: {item.get('expectancy_per_trade')}; "
            f"average win/loss: {item.get('average_win')} / {item.get('average_loss')}."
        )
        lines.append(
            f"- Portfolio visible: {item.get('portfolio_visible')}; "
            f"entry-ready at audit time: {item.get('entry_ready')}; "
            f"deep history complete: {item.get('deep_history_complete')}."
        )
        if item.get("open_position_alerts"):
            for alert in item["open_position_alerts"]:
                lines.append(
                    f"- Open loss: {alert.get('symbol')} {alert.get('side')} at "
                    f"{alert.get('leverage')}x; ROI={alert.get('roi_percent')}%; "
                    f"unrealized PnL={alert.get('unrealized_pnl')} {alert.get('pnl_currency')}."
                )
        lines.append("- Flags: " + (
            ", ".join(item.get("risk_flags") or []) if item.get("risk_flags")
            else "No flags under the defined thresholds; this is not proof of low risk."
        ))
        lines.append("")
    lines.extend([
        "## Safety",
        "",
        f"- Read-only: {audit.get('safety', {}).get('read_only')}",
        f"- Paper Trading state modified: {audit.get('safety', {}).get('paper_trading_state_modified')}",
        f"- Real exchange orders placed: {audit.get('safety', {}).get('real_exchange_orders_placed')}",
    ])
    return "\n".join(lines) + "\n"


def run_risk_audit(input_path=DEFAULT_INPUT, output_dir=DEFAULT_OUTPUT_DIR):
    input_path = Path(input_path)
    output_dir = Path(output_dir)
    report = json.loads(input_path.read_text(encoding="utf-8"))
    audit = build_risk_audit(report)
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "kopyon_tier_a_risk_audit.json"
    markdown_path = output_dir / "kopyon_tier_a_risk_audit.md"
    json_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    markdown_path.write_text(build_markdown_report(audit), encoding="utf-8")
    print(f"Risk audit complete. Tier A candidates: {audit['candidate_count']}.")
    print(f"Risk audit JSON: {json_path}")
    print(f"Risk audit Markdown: {markdown_path}")
    return audit


if __name__ == "__main__":
    run_risk_audit()
