"""Hourly Kopyon monitor and independent, persistent Paper Trading engine."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_multi_source_audit import (
    DEFAULT_MAX_API_REQUESTS,
    KopyonAuditClient,
    _as_number,
    _is_supported_crypto_usdt_symbol,
)

WATCHLIST_PATH = Path(os.getenv("KOPYON_TOP10_WATCHLIST_PATH", "Data/Signals/KopyonMultiSourceWatchlist.json"))
LEDGER_PATH = Path(os.getenv("KOPYON_PAPER_TRADING_LEDGER_PATH", "Data/Signals/KopyonPaperTradingLedger.json"))
OUTPUT_DIR = Path(os.getenv("KOPYON_TOP10_WATCHER_OUTPUT_DIR", "Data/Reports/KopyonTop10Watcher"))
DEFAULT_WATCHER_MAX_REQUESTS = 10
PAPER_MARGIN_USDT = 100.0
MAX_OPEN_MARGIN_PER_TRADER_USDT = 200.0
MAX_OPEN_TRADES_PER_TRADER_SYMBOL_SIDE = 1
TAKE_PROFIT_ROI = 0.30
STOP_LOSS_ROI = -0.20
OKX_MARK_PRICE_URL = "https://www.okx.com/api/v5/public/mark-price"


def _symbol_to_okx_swap(symbol):
    """Convert supported USDT perpetual symbols to OKX instrument IDs."""
    value = str(symbol or "").upper().replace("/", "").replace("-", "").replace("_", "")
    if not value.endswith("USDT"):
        return None
    base = value[:-4]
    if not base:
        return None
    return f"{base}-USDT-SWAP"


def fetch_okx_mark_prices(timeout=15):
    """Fetch one public OKX SWAP mark-price snapshot; no credentials are required."""
    response = requests.get(OKX_MARK_PRICE_URL, params={"instType": "SWAP"}, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    if str(payload.get("code")) != "0":
        raise RuntimeError(f"OKX mark-price API error: {payload.get('msg') or payload.get('code')}")
    prices = {}
    for ticker in payload.get("data") or []:
        instrument = str(ticker.get("instId") or "").upper()
        mark = _as_number(ticker.get("markPx"))
        if instrument.endswith("-USDT-SWAP") and mark is not None and mark > 0:
            prices[instrument] = mark
    return prices


def _position_key(source, trader_id, position):
    position_id = str(position.get("positionId") or "").strip()
    if position_id:
        identity = f"id:{position_id}"
    else:
        identity = "fallback:{}:{}:{}".format(
            str(position.get("symbol") or "").upper(),
            str(position.get("side") or "").upper(),
            str(position.get("openedAt") or ""),
        )
    return f"{source}:{trader_id}:{identity}"


def _paper_roi(entry_price, current_price, leverage, side):
    if entry_price <= 0 or current_price <= 0 or leverage <= 0:
        raise ValueError("Entry price, current price, and leverage must be positive")
    direction = 1.0 if str(side).upper() == "LONG" else -1.0
    return direction * ((current_price - entry_price) / entry_price) * leverage


def _new_ledger():
    return {"version": 1, "currency": "USDT", "margin_per_trade": PAPER_MARGIN_USDT, "trades": []}


def _update_existing_trades(ledger, mark_prices, observed_at):
    closed_now = 0
    for trade in ledger["trades"]:
        if trade.get("status") != "OPEN":
            continue
        instrument = trade.get("okx_instrument")
        current_price = mark_prices.get(instrument)
        if current_price is None or current_price <= 0:
            trade["last_price_status"] = "UNAVAILABLE"
            trade["last_checked_at"] = observed_at.isoformat()
            continue
        roi = _paper_roi(
            float(trade["entry_price"]), float(current_price),
            float(trade["leverage"]), trade["side"],
        )
        trade["last_price"] = current_price
        trade["last_roi_percent"] = roi * 100.0
        trade["last_checked_at"] = observed_at.isoformat()
        trade["last_price_status"] = "OK"
        if roi >= TAKE_PROFIT_ROI:
            trade["status"] = "CLOSED_TAKE_PROFIT"
        elif roi <= STOP_LOSS_ROI:
            trade["status"] = "CLOSED_STOP_LOSS"
        else:
            continue
        trade["exit_price"] = current_price
        trade["exit_roi_percent"] = roi * 100.0
        trade["realized_pnl_usdt_gross"] = float(trade["margin_usdt"]) * roi
        threshold_roi = TAKE_PROFIT_ROI if trade["status"] == "CLOSED_TAKE_PROFIT" else STOP_LOSS_ROI
        direction = 1.0 if str(trade["side"]).upper() == "LONG" else -1.0
        trigger_price = float(trade["entry_price"]) * (
            1.0 + direction * threshold_roi / float(trade["leverage"])
        )
        trade["exit_trigger_price"] = trigger_price
        trade["exit_price_gap_percent"] = abs(current_price - trigger_price) / trigger_price * 100.0
        trade["exit_detection"] = "MARK_PRICE_SNAPSHOT_FALLBACK"
        trade["closed_at"] = observed_at.isoformat()
        closed_now += 1
    return closed_now


def evaluate_open_position(position, tier):
    """Classify a source position under the existing Kopyon entry policy."""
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
            "entry_price": _as_number(position.get("entryPrice")),
            "mark_price": mark_price,
            "unrealized_pnl": position.get("unrealizedPnl"),
            "pnl_currency": position.get("pnlCurrency"),
            "position_id": position.get("positionId"),
            "opened_at": position.get("openedAt"),
        }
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
    if str(position.get("side") or "").upper() not in {"LONG", "SHORT"}:
        reasons.append("unsupported_position_side")
    if tier != "A":
        reasons.append("tier_b_watchlist_only")

    eligible = not reasons and roi is not None and roi > 0
    adoption_candidate = False
    if alert:
        reasons.append("loss_position_adoption_disabled")
    return {
        "status": "ENTRY_CANDIDATE" if eligible else "OPEN_POSITION_IN_LOSS" if alert else "OPEN_POSITION_NOT_ELIGIBLE",
        "entry_candidate": eligible,
        "paper_adoption_candidate": adoption_candidate,
        "symbol": position.get("symbol"),
        "side": str(position.get("side") or "").upper(),
        "leverage": leverage,
        "roi_percent": roi * 100.0 if roi is not None else None,
        "entry_price": _as_number(position.get("entryPrice")),
        "unrealized_pnl": position.get("unrealizedPnl"),
        "pnl_currency": position.get("pnlCurrency"),
        "mark_price": mark_price,
        "size": size,
        "position_id": position.get("positionId"),
        "opened_at": position.get("openedAt"),
        "alert": alert,
        "rejection_reasons": sorted(set(reasons)),
    }


def run_top10_watcher(client, watchlist, observed_at=None, ledger=None, mark_prices=None):
    """Poll up to ten traders, then independently manage persistent Paper Trades."""
    observed_at = observed_at or datetime.now(timezone.utc)
    ledger = ledger if ledger is not None else _new_ledger()
    ledger.setdefault("trades", [])
    mark_prices = mark_prices or {}
    candidates = watchlist.get("candidates") or []
    if len(candidates) > 10:
        raise ValueError("Top-ten watchlist contains more than ten traders")

    closed_count = _update_existing_trades(ledger, mark_prices, observed_at)
    known_keys = {trade.get("trade_key") for trade in ledger["trades"]}
    results = []
    opened_count = 0
    symbol_side_limit_count = 0
    trader_margin_limit_count = 0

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
            "profile_visibility": candidate.get("profile_visibility") or {},
            "profile_visibility_status": (
                "HIDDEN"
                if (candidate.get("profile_visibility") or {}).get("positions_hidden") is True
                else "VISIBLE"
                if (candidate.get("profile_visibility") or {}).get("positions_hidden") is False
                else "NOT_PROVIDED_BY_WATCHLIST"
            ),
            "portfolio_visibility_status": "NOT_CHECKED",
            "snapshot_status": "UNKNOWN",
            "positions": [],
            "alerts": [],
        }
        if not source or not trader_id:
            item["snapshot_status"] = "INVALID_WATCHLIST_ROW"
            item["portfolio_visibility_status"] = "NOT_CHECKED"
            results.append(item)
            continue
        try:
            data = client.get(source, "openPositions", {"traderId": trader_id})
        except Exception as error:
            item["snapshot_status"] = "API_ERROR"
            item["portfolio_visibility_status"] = "UNAVAILABLE"
            item["error"] = f"{type(error).__name__}: {error}"
            results.append(item)
            continue
        if data.get("hidden") is True or data.get("positionsHidden") is True:
            item["snapshot_status"] = "PORTFOLIO_HIDDEN"
            item["portfolio_visibility_status"] = "HIDDEN"
            item["hidden_position_count"] = data.get("hiddenPositions")
            results.append(item)
            continue
        positions = data.get("positions") or []
        item["snapshot_status"] = "VISIBLE"
        item["portfolio_visibility_status"] = "VISIBLE"
        item["open_position_count"] = len(positions)
        for position in positions:
            evaluated = evaluate_open_position(position, candidate.get("tier"))
            item["positions"].append(evaluated)
            if evaluated.get("alert"):
                item["alerts"].append(evaluated["alert"])
            if evaluated.get("alert") and not evaluated["entry_candidate"]:
                evaluated["paper_trade_action"] = "LOSS_POSITION_ADOPTION_DISABLED"
            if not evaluated["entry_candidate"]:
                continue
            trade_key = _position_key(source, trader_id, position)
            if trade_key in known_keys:
                evaluated["paper_trade_action"] = "ALREADY_TRACKED"
                continue
            normalized_symbol = str(evaluated.get("symbol") or "").upper()
            normalized_side = str(evaluated.get("side") or "").upper()
            open_trades = [trade for trade in ledger["trades"] if trade.get("status") == "OPEN"]
            same_symbol_side = any(
                str(trade.get("source") or "") == str(source)
                and str(trade.get("trader_id") or "") == trader_id
                and str(trade.get("symbol") or "").upper() == normalized_symbol
                and str(trade.get("side") or "").upper() == normalized_side
                for trade in open_trades
            )
            if same_symbol_side:
                symbol_side_limit_count += 1
                evaluated["paper_trade_action"] = "BLOCKED_TRADER_SYMBOL_SIDE_LIMIT"
                continue
            trader_open_margin = sum(
                float(trade.get("margin_usdt") or 0)
                for trade in open_trades
                if str(trade.get("source") or "") == str(source)
                and str(trade.get("trader_id") or "") == trader_id
            )
            if trader_open_margin + PAPER_MARGIN_USDT > MAX_OPEN_MARGIN_PER_TRADER_USDT:
                trader_margin_limit_count += 1
                evaluated["paper_trade_action"] = "BLOCKED_TRADER_MARGIN_LIMIT"
                continue
            instrument = _symbol_to_okx_swap(position.get("symbol"))
            entry_price = mark_prices.get(instrument)
            if not instrument or entry_price is None or entry_price <= 0:
                evaluated["paper_trade_action"] = "WAITING_FOR_OKX_MARK_PRICE"
                continue
            leverage = float(evaluated["leverage"])
            trade = {
                "trade_key": trade_key,
                "trade_type": "NEW_COPY_ENTRY",
                "entry_basis": "OKX_MARK_AT_ENTRY",
                "source_entry_price": evaluated.get("entry_price"),
                "source": source,
                "trader_id": trader_id,
                "trader_name": candidate.get("name"),
                "source_position_id": position.get("positionId"),
                "symbol": evaluated["symbol"],
                "side": evaluated["side"],
                "okx_instrument": instrument,
                "entry_price": float(entry_price),
                "last_price": float(entry_price),
                "leverage": leverage,
                "margin_usdt": PAPER_MARGIN_USDT,
                "notional_usdt": PAPER_MARGIN_USDT * leverage,
                "quantity": (PAPER_MARGIN_USDT * leverage) / float(entry_price),
                "take_profit_roi_percent": TAKE_PROFIT_ROI * 100.0,
                "stop_loss_roi_percent": STOP_LOSS_ROI * 100.0,
                "status": "OPEN",
                "opened_at": observed_at.isoformat(),
                "last_checked_at": observed_at.isoformat(),
                "last_roi_percent": 0.0,
                "pnl_model": "gross_before_fees_and_funding",
            }
            ledger["trades"].append(trade)
            known_keys.add(trade_key)
            opened_count += 1
            evaluated["paper_trade_action"] = "PAPER_TRADE_OPENED"
            evaluated["paper_trade_entry_price"] = float(entry_price)
        results.append(item)

    open_trades = [trade for trade in ledger["trades"] if trade.get("status") == "OPEN"]
    closed_trades = [trade for trade in ledger["trades"] if trade.get("status", "").startswith("CLOSED_")]
    return {
        "version": 2,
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
            "paper_trades_opened_this_run": opened_count,
            "paper_loss_positions_adopted_this_run": 0,
            "paper_entries_blocked_symbol_side_limit": symbol_side_limit_count,
            "paper_entries_blocked_trader_margin_limit": trader_margin_limit_count,
            "paper_trades_closed_this_run": closed_count,
            "paper_trades_open": len(open_trades),
            "paper_trades_closed_total": len(closed_trades),
            "paper_trading_gross_realized_pnl_usdt": sum(float(trade.get("realized_pnl_usdt_gross") or 0) for trade in closed_trades),
        },
        "safety": {
            "read_only_exchange_access": True,
            "paper_trading_enabled": True,
            "paper_margin_per_trade_usdt": PAPER_MARGIN_USDT,
            "take_profit_roi_percent": TAKE_PROFIT_ROI * 100.0,
            "stop_loss_roi_percent": STOP_LOSS_ROI * 100.0,
            "paper_trades_opened": opened_count,
            "paper_trades_closed": closed_count,
            "paper_trading_state_modified": bool(opened_count or closed_count or open_trades),
            "real_exchange_orders_placed": False,
            "tier_b_can_open_paper_trade": False,
            "pnl_excludes_fees_and_funding": True,
        },
        "traders": results,
        "paper_trades": ledger["trades"],
    }


def build_markdown_report(report):
    summary = report["summary"]
    lines = [
        "# Kopyon Top-10 Watch and Paper Trading",
        "",
        f"- Generated at: {report['generated_at']}",
        f"- Selected traders: {report['selected_trader_count']}",
        f"- Kopyon API requests: {report.get('api_request_count')}/{report.get('api_request_limit')}",
        f"- API budget exhausted: {report.get('api_budget_exhausted')}",
        "- Market prices: public OKX USDT perpetual mark-price snapshot.",
        "- Paper Trading: independent ledger; no real exchange orders.",
        "",
        "## Paper Trading",
        "",
        f"- Margin per trade: {PAPER_MARGIN_USDT:.2f} USDT",
        f"- Take profit: +{TAKE_PROFIT_ROI * 100:.0f}% ROI",
        f"- Stop loss: {STOP_LOSS_ROI * 100:.0f}% ROI",
        "- ROI and PnL are gross, before fees and funding.",
        f"- Opened this run: {summary['paper_trades_opened_this_run']}",
        f"- Losing open positions adopted: {summary.get('paper_loss_positions_adopted_this_run', 0)}",
        f"- Entries blocked by trader/symbol/side limit: {summary.get('paper_entries_blocked_symbol_side_limit', 0)}",
        f"- Entries blocked by trader margin limit: {summary.get('paper_entries_blocked_trader_margin_limit', 0)}",
        f"- Closed this run: {summary['paper_trades_closed_this_run']}",
        f"- Currently open: {summary['paper_trades_open']}",
        f"- Gross realized PnL: {summary['paper_trading_gross_realized_pnl_usdt']:.4f} USDT",
        "",
        "| Rank | Trader | Source | Tier | Snapshot | Profile positions hidden | Source positions | Entry candidates | Loss alerts |",
        "|---:|---|---|:---:|---|:---:|---:|---:|---:|",
    ]
    for trader in report["traders"]:
        entry_count = sum(1 for item in trader["positions"] if item.get("entry_candidate"))
        lines.append(
            f"| {trader.get('rank') or '-'} | {trader.get('name') or trader.get('trader_id')} | "
            f"{trader.get('source')} | {trader.get('tier')} | {trader.get('snapshot_status')} | "
            f"{trader.get('profile_visibility_status', 'UNKNOWN')} | "
            f"{trader.get('open_position_count', 0)} | {entry_count} | {len(trader['alerts'])} |"
        )
        for alert in trader["alerts"]:
            lines.append(
                f"  - LOSS ALERT: {alert.get('symbol')} {alert.get('side')} "
                f"ROI {alert.get('roi_percent')}% at {alert.get('leverage')}x"
            )
    lines.extend(["", "## Safety", "", "- Paper trades only; no live orders.",
                  "- Existing Binance and AI Paper Trading ledgers are not accessed or modified.",
                  "- Open Kopyon Paper Trades remain monitored even if the source trader leaves the current shortlist."])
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
    ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8")) if LEDGER_PATH.exists() else _new_ledger()
    from Src.Engines.AutonomousTechnicalAnalyst.kopyon_paper_stop_monitor import run_monitor
    stop_monitor_report = run_monitor(ledger)
    client = KopyonAuditClient(api_key, max_requests=max_requests)
    mark_prices = fetch_okx_mark_prices()
    report = run_top10_watcher(client, watchlist, ledger=ledger, mark_prices=mark_prices)
    report["stop_monitor"] = stop_monitor_report
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEDGER_PATH.write_text(json.dumps(ledger, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "kopyon_top10_position_watch.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (OUTPUT_DIR / "kopyon_top10_position_watch.md").write_text(build_markdown_report(report), encoding="utf-8")
    print(build_markdown_report(report))


if __name__ == "__main__":
    main()
