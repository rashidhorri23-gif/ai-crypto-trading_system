"""Five-minute, public-OKX candle monitor for Kopyon Paper Trading exits.

This module never calls Kopyon and never places exchange orders.
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests

from Src.Engines.AutonomousTechnicalAnalyst.kopyon_top10_position_watcher import (
    LEDGER_PATH,
    OUTPUT_DIR,
    _paper_roi,
    _symbol_to_okx_swap,
)

OKX_CANDLES_URL = "https://www.okx.com/api/v5/market/candles"
CANDLE_LIMIT = 10
TAKE_PROFIT_ROI = 0.30
STOP_LOSS_ROI = -0.20


def fetch_confirmed_candles(instrument, timeout=15):
    """Fetch recent confirmed one-minute candles from public OKX market data."""
    response = requests.get(
        OKX_CANDLES_URL,
        params={"instId": instrument, "bar": "1m", "limit": str(CANDLE_LIMIT)},
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    if str(payload.get("code")) != "0":
        raise RuntimeError(
            f"OKX candle API error for {instrument}: {payload.get('msg') or payload.get('code')}"
        )
    candles = []
    for row in payload.get("data") or []:
        if len(row) < 9 or str(row[8]) != "1":
            continue
        try:
            candle = {
                "timestamp_ms": int(row[0]),
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
            }
        except (TypeError, ValueError):
            continue
        if candle["open"] > 0 and candle["high"] > 0 and candle["low"] > 0 and candle["close"] > 0:
            candles.append(candle)
    return sorted(candles, key=lambda item: item["timestamp_ms"])


def _trigger_prices(trade):
    entry = float(trade["entry_price"])
    leverage = float(trade["leverage"])
    side = str(trade["side"]).upper()
    if entry <= 0 or leverage <= 0 or side not in {"LONG", "SHORT"}:
        raise ValueError("Invalid Paper trade entry, leverage, or side")
    direction = 1.0 if side == "LONG" else -1.0
    return (
        entry * (1.0 + direction * TAKE_PROFIT_ROI / leverage),
        entry * (1.0 + direction * STOP_LOSS_ROI / leverage),
    )


def _candle_exit(trade, candle):
    """Return a conservative OHLC stop/target fill; stop wins if both touch."""
    take_profit, stop_loss = _trigger_prices(trade)
    side = str(trade["side"]).upper()
    opened = candle["open"]
    high = candle["high"]
    low = candle["low"]

    if side == "LONG":
        if opened <= stop_loss:
            return "CLOSED_STOP_LOSS", opened, stop_loss
        if opened >= take_profit:
            return "CLOSED_TAKE_PROFIT", opened, take_profit
        if low <= stop_loss:
            return "CLOSED_STOP_LOSS", stop_loss, stop_loss
        if high >= take_profit:
            return "CLOSED_TAKE_PROFIT", take_profit, take_profit
    else:
        if opened >= stop_loss:
            return "CLOSED_STOP_LOSS", opened, stop_loss
        if opened <= take_profit:
            return "CLOSED_TAKE_PROFIT", opened, take_profit
        if high >= stop_loss:
            return "CLOSED_STOP_LOSS", stop_loss, stop_loss
        if low <= take_profit:
            return "CLOSED_TAKE_PROFIT", take_profit, take_profit
    return None


def update_paper_trades(ledger, candles_by_instrument, observed_at=None):
    """Update open Paper trades from completed 1m candles, without exchange execution."""
    observed_at = observed_at or datetime.now(timezone.utc)
    closed = []
    errors = []
    checked = 0
    for trade in ledger.get("trades", []):
        if trade.get("status") != "OPEN":
            continue
        instrument = trade.get("okx_instrument") or _symbol_to_okx_swap(trade.get("symbol"))
        candles = candles_by_instrument.get(instrument)
        if candles is None:
            errors.append({"instrument": instrument, "reason": "CANDLE_DATA_UNAVAILABLE"})
            continue
        if not candles:
            errors.append({"instrument": instrument, "reason": "NO_CONFIRMED_CANDLES"})
            continue

        previous_ts = trade.get("last_stop_monitor_candle_ts")
        if previous_ts is None:
            # For legacy positions, never replay old candles on first monitor startup.
            new_candles = candles[-1:]
        else:
            new_candles = [c for c in candles if c["timestamp_ms"] > int(previous_ts)]
        if not new_candles:
            continue

        for candle in new_candles:
            checked += 1
            trade["last_stop_monitor_candle_ts"] = candle["timestamp_ms"]
            trade["last_price"] = candle["close"]
            trade["last_roi_percent"] = _paper_roi(
                float(trade["entry_price"]), candle["close"],
                float(trade["leverage"]), trade["side"],
            ) * 100.0
            trade["last_checked_at"] = observed_at.isoformat()
            trade["last_price_status"] = "OK"
            outcome = _candle_exit(trade, candle)
            if outcome is None:
                continue

            status, exit_price, trigger_price = outcome
            trade["status"] = status
            trade["exit_price"] = exit_price
            trade["exit_trigger_price"] = trigger_price
            trade["exit_roi_percent"] = _paper_roi(
                float(trade["entry_price"]), exit_price,
                float(trade["leverage"]), trade["side"],
            ) * 100.0
            trade["realized_pnl_usdt_gross"] = (
                float(trade["margin_usdt"]) * trade["exit_roi_percent"] / 100.0
            )
            trade["exit_price_gap_percent"] = (
                abs(exit_price - trigger_price) / trigger_price * 100.0
                if trigger_price > 0 else None
            )
            trade["exit_candle_timestamp_ms"] = candle["timestamp_ms"]
            trade["exit_detection"] = "CONFIRMED_1M_OHLC"
            trade["closed_at"] = observed_at.isoformat()
            closed.append(trade)
            break

    return {
        "checked_candles": checked,
        "closed_this_run": len(closed),
        "closed_trades": closed,
        "data_errors": errors,
        "open_trades": sum(1 for t in ledger.get("trades", []) if t.get("status") == "OPEN"),
        "closed_trades_total": sum(1 for t in ledger.get("trades", []) if str(t.get("status", "")).startswith("CLOSED_")),
        "gross_realized_pnl_usdt": sum(
            float(t.get("realized_pnl_usdt_gross") or 0)
            for t in ledger.get("trades", [])
            if str(t.get("status", "")).startswith("CLOSED_")
        ),
    }


def run_monitor(ledger, candle_fetcher=fetch_confirmed_candles, observed_at=None):
    observed_at = observed_at or datetime.now(timezone.utc)
    instruments = sorted({
        t.get("okx_instrument") or _symbol_to_okx_swap(t.get("symbol"))
        for t in ledger.get("trades", [])
        if t.get("status") == "OPEN"
    } - {None})
    candles = {}
    errors = []
    for instrument in instruments:
        try:
            candles[instrument] = candle_fetcher(instrument)
        except Exception as error:
            errors.append({
                "instrument": instrument,
                "reason": f"{type(error).__name__}: {error}",
            })
    summary = update_paper_trades(ledger, candles, observed_at)
    summary["data_errors"].extend(errors)
    summary["generated_at"] = observed_at.isoformat()
    summary["instruments_checked"] = len(instruments)
    summary["public_market_data_only"] = True
    summary["kopyon_api_requests"] = 0
    summary["real_exchange_orders_placed"] = False
    return summary


def main():
    if not LEDGER_PATH.exists():
        print("No Paper Trading ledger exists; stop monitor has nothing to process.")
        return
    ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    report = run_monitor(ledger)
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEDGER_PATH.write_text(json.dumps(ledger, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = OUTPUT_DIR / "kopyon_paper_stop_monitor.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
