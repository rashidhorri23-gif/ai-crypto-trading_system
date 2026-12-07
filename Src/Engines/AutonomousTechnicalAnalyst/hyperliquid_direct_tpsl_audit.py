"""Read-only direct Hyperliquid TP/SL audit for Kopyon leaderboard traders."""
import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import requests

KOPYON_ROOT = "https://api.kopyon.com/v5"
HYPERLIQUID_INFO_URL = "https://api.hyperliquid.xyz/info"
TIMEOUT = 25
OUTPUT_DIR = Path("Data/Reports/HyperliquidDirectAudit")


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_exit_order(order):
    order_type = str(order.get("orderType") or "").lower()
    return bool(order.get("isTrigger") and order.get("reduceOnly")
        and _number(order.get("triggerPx")) not in (None, 0.0)
        and (order.get("isPositionTpsl") or "take profit" in order_type or "stop" in order_type))


def flatten_frontend_orders(orders):
    """Flatten child TP/SL orders and deduplicate by oid."""
    result, seen = [], set()

    def visit(order):
        if not isinstance(order, dict):
            return
        oid = order.get("oid")
        key = ("oid", str(oid)) if oid is not None else ("json", json.dumps(order, sort_keys=True, default=str))
        if key not in seen:
            seen.add(key)
            result.append(order)
        for child in order.get("children") or []:
            visit(child)

    for order in orders or []:
        visit(order)
    return result


def summarize_historical_exit_orders(records, sample_limit=20):
    """Summarize TP/SL-like records from Hyperliquid's last-2000 historical orders."""
    statuses, examples = Counter(), []
    for record in records or []:
        if not isinstance(record, dict):
            continue
        order = record.get("order") or {}
        if not _is_exit_order(order):
            continue
        status = str(record.get("status") or "UNKNOWN")
        statuses[status] += 1
        if len(examples) < sample_limit:
            examples.append({
                "coin": order.get("coin"), "order_id": order.get("oid"),
                "order_type": order.get("orderType"), "trigger_price": order.get("triggerPx"),
                "status": status, "status_timestamp": record.get("statusTimestamp"),
            })
    return {"total": sum(statuses.values()), "by_status": dict(sorted(statuses.items())),
            "examples": examples,
            "scope": "up to the 2000 most recent historical orders returned by Hyperliquid"}


def _closing_side(position_side):
    side = str(position_side or "").upper()
    if side in {"LONG", "BUY", "B"}:
        return "A"
    if side in {"SHORT", "SELL", "S"}:
        return "B"
    return None


def _normalize_coin(symbol):
    coin = str(symbol or "").upper()
    for suffix in ("USDT", "USDC", "USD"):
        if coin.endswith(suffix):
            return coin[:-len(suffix)]
    return coin


def match_exit_orders(positions, orders):
    matches, unmatched = [], []
    for order in flatten_frontend_orders(orders):
        if not _is_exit_order(order):
            continue
        coin = str(order.get("coin") or "").upper()
        candidates = [p for p in positions
            if _normalize_coin(p.get("symbol")) == coin
            and _closing_side(p.get("side")) == order.get("side")]
        record = {
            "coin": coin, "order_id": order.get("oid"), "order_type": order.get("orderType"),
            "trigger_price": order.get("triggerPx"), "is_position_tpsl": bool(order.get("isPositionTpsl")),
            "reduce_only": bool(order.get("reduceOnly")), "is_trigger": bool(order.get("isTrigger")),
            "matched_position_count": len(candidates),
            "matched_position_side": candidates[0].get("side") if len(candidates) == 1 else None,
            "classification": "MATCHED_EXIT_ORDER" if len(candidates) == 1
                else "AMBIGUOUS_MATCH" if len(candidates) > 1 else "UNMATCHED_EXIT_ORDER",
        }
        (matches if len(candidates) == 1 else unmatched).append(record)
    return matches, unmatched


def _post_info(session, payload):
    response = session.post(HYPERLIQUID_INFO_URL, json=payload,
        headers={"Content-Type": "application/json"}, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def run_audit(api_key, sample_size=5, session=None, output_dir=OUTPUT_DIR):
    if not api_key:
        raise ValueError("KOPYON_API_KEY is required.")
    if not 1 <= sample_size <= 10:
        raise ValueError("sample_size must be between 1 and 10.")
    http = session or requests.Session()
    response = http.get(f"{KOPYON_ROOT}/hyperliquid/traders",
        headers={"X-API-KEY": api_key},
        params={"period": "30D", "sortBy": "pnl", "order": "DESC",
                "minAccountValue": "10000", "minVolume": "10000",
                "page": 1, "rows": max(20, sample_size)}, timeout=TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("error"):
        raise RuntimeError(f"Kopyon leaderboard error: {payload}")
    traders = ((payload.get("data") or {}).get("traders") or [])[:sample_size]
    results = []

    for trader in traders:
        address = str(trader.get("traderId") or "").strip()
        item = {"trader_id": address, "name": trader.get("name"), "open_positions": [],
            "direct_open_orders": [], "matched_exit_orders": [], "unmatched_exit_orders": [],
            "historical_exit_orders": {"total": 0, "by_status": {}, "examples": []},
            "historical_orders_status": "NOT_REQUESTED", "status": "SKIPPED_INVALID_ADDRESS"}
        if len(address) != 42 or not address.startswith("0x"):
            results.append(item)
            continue

        pr = http.get(f"{KOPYON_ROOT}/hyperliquid/openPositions",
            headers={"X-API-KEY": api_key}, params={"traderId": address}, timeout=TIMEOUT)
        pr.raise_for_status()
        pdata = (pr.json().get("data") or {})
        positions = pdata.get("positions") or []
        item["positions_hidden"] = bool(pdata.get("hidden", False))
        item["open_positions"] = [{"symbol": p.get("symbol"), "side": p.get("side"),
            "entry_price": p.get("entryPrice"), "mark_price": p.get("markPrice"),
            "leverage": p.get("leverage"), "roi": p.get("roi")} for p in positions]

        orders = _post_info(http, {"type": "frontendOpenOrders", "user": address})
        item["direct_open_orders"] = orders if isinstance(orders, list) else []
        item["matched_exit_orders"], item["unmatched_exit_orders"] = match_exit_orders(
            positions, item["direct_open_orders"])

        try:
            historical = _post_info(http, {"type": "historicalOrders", "user": address})
            if not isinstance(historical, list):
                raise ValueError("historicalOrders returned a non-list response")
            item["historical_exit_orders"] = summarize_historical_exit_orders(historical)
            item["historical_orders_status"] = "OK"
        except (requests.RequestException, ValueError) as exc:
            item["historical_orders_status"] = "UNAVAILABLE"
            item["historical_orders_error"] = str(exc)[:300]
        item["status"] = "OK"
        results.append(item)

    status_totals = Counter()
    for trader in results:
        status_totals.update(trader.get("historical_exit_orders", {}).get("by_status", {}))
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(), "sample_size": sample_size,
        "sampled_traders": len(results),
        "traders_with_visible_positions": sum(bool(x.get("open_positions")) for x in results),
        "matched_active_exit_orders": sum(len(x["matched_exit_orders"]) for x in results),
        "unmatched_exit_orders": sum(len(x["unmatched_exit_orders"]) for x in results),
        "historical_exit_orders_total": sum(x.get("historical_exit_orders", {}).get("total", 0) for x in results),
        "historical_exit_orders_by_status": dict(sorted(status_totals.items())),
        "traders_with_historical_orders_available": sum(x.get("historical_orders_status") == "OK" for x in results),
        "traders": results,
        "safety": {"read_only": True, "paper_trading_state_modified": False,
                   "real_exchange_orders_placed": False},
    }
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "hyperliquid_direct_tpsl_audit.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["# Hyperliquid Direct TP/SL Audit", "",
        f"- Generated: {report['generated_at']}",
        f"- Traders sampled: {report['sampled_traders']}",
        f"- Traders with visible positions: {report['traders_with_visible_positions']}",
        f"- Matched active exit orders: {report['matched_active_exit_orders']}",
        f"- Unmatched/ambiguous active exit orders: {report['unmatched_exit_orders']}",
        f"- Historical TP/SL-like orders (last 2,000 per trader): {report['historical_exit_orders_total']}",
        f"- Historical TP/SL order statuses: {report['historical_exit_orders_by_status']}",
        f"- Traders with historical-order endpoint available: {report['traders_with_historical_orders_available']}",
        "- Read-only: no Paper Trading state changes; no real orders.", ""]
    for trader in results:
        history = trader.get("historical_exit_orders", {})
        lines += [f"## {trader.get('name') or trader['trader_id']}",
            f"- Status: {trader['status']}",
            f"- Visible open positions: {len(trader['open_positions'])}",
            f"- Active open orders returned: {len(trader['direct_open_orders'])}",
            f"- Matched active TP/SL candidates: {len(trader['matched_exit_orders'])}",
            f"- Historical TP/SL-like orders: {history.get('total', 0)}",
            f"- Historical order status: {trader.get('historical_orders_status')}"]
        if history.get("by_status"):
            lines.append(f"- Historical TP/SL statuses: {history['by_status']}")
        if trader.get("positions_hidden"):
            lines.append("- Portfolio is marked hidden; empty positions are not interpreted as closed.")
        lines.append("")
    (out / "hyperliquid_direct_tpsl_audit.md").write_text("\n".join(lines), encoding="utf-8")
    summary_keys = ("sampled_traders", "traders_with_visible_positions",
        "matched_active_exit_orders", "unmatched_exit_orders", "historical_exit_orders_total",
        "historical_exit_orders_by_status", "traders_with_historical_orders_available")
    print(json.dumps({k: report[k] for k in summary_keys}, indent=2))
    return report


if __name__ == "__main__":
    run_audit(os.getenv("KOPYON_API_KEY"),
        sample_size=int(os.getenv("HYPERLIQUID_AUDIT_SAMPLE_SIZE", "5")))
