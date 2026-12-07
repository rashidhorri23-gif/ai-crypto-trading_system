"""Read-only direct Hyperliquid TP/SL audit for Kopyon leaderboard traders."""

import json
import os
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
    """Only classify an order as an exit candidate when explicit fields support it."""
    order_type = str(order.get("orderType") or "").lower()
    return bool(
        order.get("isTrigger")
        and order.get("reduceOnly")
        and _number(order.get("triggerPx")) not in (None, 0.0)
        and (
            order.get("isPositionTpsl")
            or "take profit" in order_type
            or "stop" in order_type
        )
    )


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
    """Match active reduce-only trigger orders to visible positions by coin and closing side."""
    matches = []
    unmatched = []
    for order in orders:
        if not _is_exit_order(order):
            continue
        coin = str(order.get("coin") or "").upper()
        candidates = [
            position for position in positions
            if _normalize_coin(position.get("symbol")) == coin
            and _closing_side(position.get("side")) == order.get("side")
        ]
        record = {
            "coin": coin,
            "order_id": order.get("oid"),
            "order_type": order.get("orderType"),
            "trigger_price": order.get("triggerPx"),
            "is_position_tpsl": bool(order.get("isPositionTpsl")),
            "reduce_only": bool(order.get("reduceOnly")),
            "is_trigger": bool(order.get("isTrigger")),
            "matched_position_count": len(candidates),
            "matched_position_side": candidates[0].get("side") if len(candidates) == 1 else None,
            "classification": (
                "MATCHED_EXIT_ORDER" if len(candidates) == 1
                else "AMBIGUOUS_MATCH" if len(candidates) > 1
                else "UNMATCHED_EXIT_ORDER"
            ),
        }
        (matches if len(candidates) == 1 else unmatched).append(record)
    return matches, unmatched


def _post_info(session, payload):
    response = session.post(
        HYPERLIQUID_INFO_URL,
        json=payload,
        headers={"Content-Type": "application/json"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


def run_audit(api_key, sample_size=5, session=None, output_dir=OUTPUT_DIR):
    if not api_key:
        raise ValueError("KOPYON_API_KEY is required.")
    if not 1 <= sample_size <= 10:
        raise ValueError("sample_size must be between 1 and 10.")

    http = session or requests.Session()
    response = http.get(
        f"{KOPYON_ROOT}/hyperliquid/traders",
        headers={"X-API-KEY": api_key},
        params={
            "period": "30D", "sortBy": "pnl", "order": "DESC",
            "minAccountValue": "10000", "minVolume": "10000",
            "page": 1, "rows": max(20, sample_size),
        },
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("error"):
        raise RuntimeError(f"Kopyon leaderboard error: {payload}")
    leaderboard = payload.get("data") or {}
    traders = (leaderboard.get("traders") or [])[:sample_size]

    results = []
    for trader in traders:
        address = str(trader.get("traderId") or "").strip()
        item = {
            "trader_id": address,
            "name": trader.get("name"),
            "open_positions": [],
            "direct_open_orders": [],
            "matched_exit_orders": [],
            "unmatched_exit_orders": [],
            "status": "SKIPPED_INVALID_ADDRESS",
        }
        if len(address) != 42 or not address.startswith("0x"):
            results.append(item)
            continue

        positions_response = http.get(
            f"{KOPYON_ROOT}/hyperliquid/openPositions",
            headers={"X-API-KEY": api_key},
            params={"traderId": address},
            timeout=TIMEOUT,
        )
        positions_response.raise_for_status()
        positions_payload = positions_response.json()
        positions_data = positions_payload.get("data") or {}
        positions = positions_data.get("positions") or []
        item["positions_hidden"] = bool(positions_data.get("hidden", False))
        item["open_positions"] = [
            {
                "symbol": p.get("symbol"),
                "side": p.get("side"),
                "entry_price": p.get("entryPrice"),
                "mark_price": p.get("markPrice"),
                "leverage": p.get("leverage"),
                "roi": p.get("roi"),
            }
            for p in positions
        ]

        orders = _post_info(http, {"type": "frontendOpenOrders", "user": address})
        item["direct_open_orders"] = orders if isinstance(orders, list) else []
        matched, unmatched = match_exit_orders(positions, item["direct_open_orders"])
        item["matched_exit_orders"] = matched
        item["unmatched_exit_orders"] = unmatched
        item["status"] = "OK"
        results.append(item)

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sample_size": sample_size,
        "sampled_traders": len(results),
        "traders_with_visible_positions": sum(bool(x.get("open_positions")) for x in results),
        "matched_active_exit_orders": sum(len(x["matched_exit_orders"]) for x in results),
        "unmatched_exit_orders": sum(len(x["unmatched_exit_orders"]) for x in results),
        "traders": results,
        "safety": {
            "read_only": True,
            "paper_trading_state_modified": False,
            "real_exchange_orders_placed": False,
        },
    }
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "hyperliquid_direct_tpsl_audit.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    lines = [
        "# Hyperliquid Direct TP/SL Audit",
        "",
        f"- Generated: {report['generated_at']}",
        f"- Traders sampled: {report['sampled_traders']}",
        f"- Traders with visible positions: {report['traders_with_visible_positions']}",
        f"- Matched active exit orders: {report['matched_active_exit_orders']}",
        f"- Unmatched/ambiguous exit orders: {report['unmatched_exit_orders']}",
        "- Read-only: no Paper Trading state changes; no real orders.",
        "",
    ]
    for trader in results:
        lines.append(f"## {trader.get('name') or trader['trader_id']}")
        lines.append(f"- Status: {trader['status']}")
        lines.append(f"- Visible open positions: {len(trader['open_positions'])}")
        lines.append(f"- Matched active TP/SL candidates: {len(trader['matched_exit_orders'])}")
        for order in trader["matched_exit_orders"]:
            lines.append(
                f"  - {order['coin']} {order['order_type']} trigger={order['trigger_price']} "
                f"position={order['matched_position_side']} oid={order['order_id']}"
            )
        if trader.get("positions_hidden"):
            lines.append("- Portfolio is marked hidden; empty positions are not interpreted as closed.")
        lines.append("")
    (out / "hyperliquid_direct_tpsl_audit.md").write_text(
        "\n".join(lines), encoding="utf-8"
    )
    print(json.dumps({k: report[k] for k in (
        "sampled_traders", "traders_with_visible_positions",
        "matched_active_exit_orders", "unmatched_exit_orders"
    )}, indent=2))
    return report


if __name__ == "__main__":
    run_audit(
        os.getenv("KOPYON_API_KEY"),
        sample_size=int(os.getenv("HYPERLIQUID_AUDIT_SAMPLE_SIZE", "5")),
    )
