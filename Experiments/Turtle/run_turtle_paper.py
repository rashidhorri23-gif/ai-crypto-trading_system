import csv
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE_URL = "https://www.okx.com"
ROOT = Path("Data/Turtle")
STATE_FILE = ROOT / "state.json"
TRADES_FILE = ROOT / "trades.csv"
EQUITY_FILE = ROOT / "daily_equity.csv"
SUMMARY_FILE = ROOT / "summary.json"

INITIAL_CAPITAL = 10000.0
TARGET_ASSETS = 50
UNIVERSE_VERSION = 3
ASSET_ALLOCATION = INITIAL_CAPITAL / TARGET_ASSETS
ENTRY_DAYS = 20
EXIT_DAYS = 10
ATR_PERIOD = 20
ATR_STOP_MULTIPLE = 2.0
FEE_RATE = 0.0005
SLIPPAGE_RATE = 0.0002
TEST_DAYS = 30
CANDLE_MS = 86400000
TIMEOUT = 25

TRADE_FIELDS = [
    "symbol", "side", "entry_time", "entry_price", "exit_time",
    "exit_price", "quantity", "gross_pnl", "fees", "slippage_cost",
    "net_pnl", "exit_reason"
]


def utc_now():
    return datetime.now(timezone.utc)


def iso(ts):
    return datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat()


def api_get(path, params=None):
    response = requests.get(BASE_URL + path, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    if payload.get("code") != "0":
        raise RuntimeError("OKX API error: " + str(payload.get("msg")))
    return payload.get("data", [])


def base_from_instrument_id(inst_id):
    parts = str(inst_id or "").split("-")
    return parts[0] if len(parts) >= 2 else ""


def is_eligible_usdt_swap(instrument, spot_bases, excluded_bases):
    inst_id = instrument.get("instId", "")
    base = base_from_instrument_id(inst_id)
    return (
        instrument.get("state") == "live"
        and instrument.get("settleCcy") == "USDT"
        and instrument.get("ctType") == "linear"
        and inst_id.endswith("-USDT-SWAP")
        and base in spot_bases
        and base not in excluded_bases
    )


def select_top_symbols():
    swap_instruments = api_get("/api/v5/public/instruments", {"instType": "SWAP"})
    spot_instruments = api_get("/api/v5/public/instruments", {"instType": "SPOT"})
    tickers = api_get("/api/v5/market/tickers", {"instType": "SWAP"})

    # OKX instrument metadata can omit or inconsistently populate baseCcy.
    # Derive the base asset from the canonical instrument ID instead.
    spot_bases = {
        base_from_instrument_id(item.get("instId"))
        for item in spot_instruments
        if item.get("state") == "live"
        and item.get("instId", "").endswith("-USDT")
    }
    excluded_bases = {
        "SOXL", "NVDA", "SNDK", "ANTHROPIC", "TSLA", "AAPL", "MSFT",
        "MSTR", "COIN", "AMZN", "GOOGL", "META", "PLTR", "INTC",
        "AMD", "SMCI", "NFLX", "BABA", "ORCL", "AVGO", "HOOD",
        "TQQQ", "SPY", "QQQ", "US100", "US500", "SPX", "DJI",
        "GOLD", "SILVER", "XAU", "XAG", "OIL", "WTI", "BRENT"
    }
    live = {
        item["instId"]: item
        for item in swap_instruments
        if is_eligible_usdt_swap(item, spot_bases, excluded_bases)
    }

    ranked = []
    for ticker in tickers:
        symbol = ticker.get("instId")
        if symbol not in live:
            continue
        last = float(ticker.get("last") or 0)
        base_volume = float(ticker.get("volCcy24h") or 0)
        turnover = base_volume * last
        if turnover > 0 and last > 0:
            ranked.append((turnover, symbol))

    ranked.sort(reverse=True)
    selected = ranked[:TARGET_ASSETS]
    if len(selected) != TARGET_ASSETS:
        raise RuntimeError(
            "Only " + str(len(selected)) + " eligible symbols found; "
            + str(len(spot_bases)) + " live USDT spot bases and "
            + str(len(live)) + " eligible USDT linear swaps were detected. "
            + "No test was started."
        )
    symbols = [symbol for _, symbol in selected]
    ranking = [
        {"symbol": symbol, "turnover_24h_usdt_est": round(value, 2)}
        for value, symbol in selected
    ]
    print(
        "Universe validation: "
        + str(len(spot_bases)) + " live USDT spot bases; "
        + str(len(live)) + " eligible USDT linear swaps; "
        + str(len(symbols)) + " selected."
    )
    return symbols, ranking


def fetch_daily_candles(symbol):
    rows = api_get(
        "/api/v5/market/candles",
        {"instId": symbol, "bar": "1Dutc", "limit": "100"}
    )
    candles = []
    for row in rows:
        if len(row) < 9:
            continue
        candles.append({
            "ts": int(row[0]),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
            "confirm": str(row[8])
        })
    candles.sort(key=lambda item: item["ts"])
    unique = {item["ts"]: item for item in candles}
    return sorted(unique.values(), key=lambda item: item["ts"])


def true_ranges(candles):
    values = []
    previous_close = None
    for candle in candles:
        if previous_close is None:
            tr = candle["high"] - candle["low"]
        else:
            tr = max(
                candle["high"] - candle["low"],
                abs(candle["high"] - previous_close),
                abs(candle["low"] - previous_close)
            )
        values.append(tr)
        previous_close = candle["close"]
    return values


def atr_series(candles, period=ATR_PERIOD):
    trs = true_ranges(candles)
    result = [None] * len(candles)
    if len(trs) < period:
        return result
    current = sum(trs[:period]) / period
    result[period - 1] = current
    for index in range(period, len(trs)):
        current = ((current * (period - 1)) + trs[index]) / period
        result[index] = current
    return result


def channel_levels(candles, index, period):
    start = index - period
    if start < 0:
        return None, None
    window = candles[start:index]
    return (
        max(item["high"] for item in window),
        min(item["low"] for item in window)
    )


def load_state():
    if not STATE_FILE.exists():
        return None
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def save_state(state):
    ROOT.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def append_csv(path, fields, row):
    ROOT.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    with path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        if not exists:
            writer.writeheader()
        writer.writerow({key: row.get(key, "") for key in fields})


def mark_to_market(state):
    total = INITIAL_CAPITAL
    for item in state["assets"].values():
        total += float(item["realized_pnl"])
        position = item.get("position")
        if position:
            price = float(item.get("last_price") or position["entry_price"])
            direction = 1 if position["side"] == "LONG" else -1
            total += direction * position["quantity"] * (price - position["entry_price"])
    return total


def execute_entry(state, symbol, asset, side, raw_price, atr, timestamp):
    if asset.get("position") is not None:
        return
    if atr is None or atr <= 0 or raw_price <= 0:
        return
    direction = 1 if side == "LONG" else -1
    fill = raw_price * (1 + SLIPPAGE_RATE * direction)
    quantity = ASSET_ALLOCATION / fill
    entry_fee = fill * quantity * FEE_RATE
    slippage_cost = abs(fill - raw_price) * quantity
    stop = fill - direction * ATR_STOP_MULTIPLE * atr
    asset["realized_pnl"] -= entry_fee
    asset["position"] = {
        "side": side,
        "entry_time": iso(timestamp),
        "entry_ts": timestamp,
        "entry_price": fill,
        "raw_entry_price": raw_price,
        "quantity": quantity,
        "stop_price": stop,
        "entry_atr": atr,
        "entry_fee": entry_fee,
        "entry_slippage_cost": slippage_cost
    }
    asset["pending"] = None


def execute_exit(state, symbol, asset, raw_price, timestamp, reason):
    position = asset.get("position")
    if not position:
        asset["pending"] = None
        return
    direction = 1 if position["side"] == "LONG" else -1
    fill = raw_price * (1 - SLIPPAGE_RATE * direction)
    quantity = position["quantity"]
    gross = direction * quantity * (fill - position["entry_price"])
    exit_fee = fill * quantity * FEE_RATE
    fees = position["entry_fee"] + exit_fee
    slippage_cost = position["entry_slippage_cost"] + abs(fill - raw_price) * quantity
    net = gross - exit_fee
    asset["realized_pnl"] += gross - exit_fee
    append_csv(TRADES_FILE, TRADE_FIELDS, {
        "symbol": symbol,
        "side": position["side"],
        "entry_time": position["entry_time"],
        "entry_price": round(position["entry_price"], 10),
        "exit_time": iso(timestamp),
        "exit_price": round(fill, 10),
        "quantity": round(quantity, 10),
        "gross_pnl": round(gross, 6),
        "fees": round(fees, 6),
        "slippage_cost": round(slippage_cost, 6),
        "net_pnl": round(net - position["entry_fee"], 6),
        "exit_reason": reason
    })
    asset["position"] = None
    asset["pending"] = None


def process_symbol(state, symbol, candles):
    asset = state["assets"][symbol]
    if len(candles) < max(ENTRY_DAYS, EXIT_DAYS, ATR_PERIOD) + 2:
        raise RuntimeError("Insufficient daily candles for " + symbol)

    atrs = atr_series(candles)
    completed = [i for i, candle in enumerate(candles) if candle["confirm"] == "1"]
    if not completed:
        raise RuntimeError("No completed daily candles for " + symbol)

    last_processed = asset.get("last_processed_ts")
    if last_processed is None:
        # Use the latest completed candle only as the initial observation.
        # The forward test starts with the next daily candle, not historical trades.
        asset["last_processed_ts"] = candles[completed[-1]]["ts"]
        last_processed = asset["last_processed_ts"]

    new_indices = [
        i for i in completed
        if candles[i]["ts"] > last_processed
    ]

    for index in new_indices:
        candle = candles[index]
        timestamp = candle["ts"]
        upper20, lower20 = channel_levels(candles, index, ENTRY_DAYS)
        upper10, lower10 = channel_levels(candles, index, EXIT_DAYS)
        atr = atrs[index - 1] if index > 0 else None
        position = asset.get("position")

        if position:
            candidates = []
            if position["side"] == "LONG":
                if candle["low"] <= position["stop_price"]:
                    candidates.append((position["stop_price"], "ATR_2N_STOP"))
                if lower10 is not None and candle["low"] <= lower10:
                    candidates.append((lower10, "DONCHIAN_10_EXIT"))
                if candidates:
                    level, reason = max(candidates, key=lambda item: item[0])
                    fill = candle["open"] if candle["open"] <= level else level
                    execute_exit(state, symbol, asset, fill, timestamp, reason)
            else:
                if candle["high"] >= position["stop_price"]:
                    candidates.append((position["stop_price"], "ATR_2N_STOP"))
                if upper10 is not None and candle["high"] >= upper10:
                    candidates.append((upper10, "DONCHIAN_10_EXIT"))
                if candidates:
                    level, reason = min(candidates, key=lambda item: item[0])
                    fill = candle["open"] if candle["open"] >= level else level
                    execute_exit(state, symbol, asset, fill, timestamp, reason)

        elif upper20 is not None and lower20 is not None and atr is not None:
            long_hit = candle["high"] >= upper20
            short_hit = candle["low"] <= lower20

            if long_hit and short_hit:
                asset["ambiguous_bars"] = int(asset.get("ambiguous_bars", 0)) + 1
            elif long_hit:
                fill = candle["open"] if candle["open"] >= upper20 else upper20
                execute_entry(state, symbol, asset, "LONG", fill, atr, timestamp)
            elif short_hit:
                fill = candle["open"] if candle["open"] <= lower20 else lower20
                execute_entry(state, symbol, asset, "SHORT", fill, atr, timestamp)

            # A newly opened position can hit its initial 2N stop on the same
            # daily candle. With OHLC-only data, assume the stop was hit.
            position = asset.get("position")
            if position:
                candidates = []
                if position["side"] == "LONG":
                    if candle["low"] <= position["stop_price"]:
                        candidates.append((position["stop_price"], "ATR_2N_STOP"))
                    if lower10 is not None and candle["low"] <= lower10:
                        candidates.append((lower10, "DONCHIAN_10_EXIT"))
                    if candidates:
                        level, reason = max(candidates, key=lambda item: item[0])
                        fill = candle["open"] if candle["open"] <= level else level
                        execute_exit(state, symbol, asset, fill, timestamp, reason)
                else:
                    if candle["high"] >= position["stop_price"]:
                        candidates.append((position["stop_price"], "ATR_2N_STOP"))
                    if upper10 is not None and candle["high"] >= upper10:
                        candidates.append((upper10, "DONCHIAN_10_EXIT"))
                    if candidates:
                        level, reason = min(candidates, key=lambda item: item[0])
                        fill = candle["open"] if candle["open"] >= level else level
                        execute_exit(state, symbol, asset, fill, timestamp, reason)

        asset["last_price"] = candle["close"]
        asset["last_processed_ts"] = timestamp

    if not new_indices:
        latest = candles[completed[-1]]
        asset["last_price"] = latest["close"]


def summarize(state):
    closed = []
    if TRADES_FILE.exists():
        with TRADES_FILE.open(encoding="utf-8") as handle:
            closed = list(csv.DictReader(handle))
    pnl = sum(float(row["net_pnl"] or 0) for row in closed)
    gross_wins = sum(max(0, float(row["net_pnl"] or 0)) for row in closed)
    gross_losses = abs(sum(min(0, float(row["net_pnl"] or 0)) for row in closed))
    wins = sum(1 for row in closed if float(row["net_pnl"] or 0) > 0)
    losses = sum(1 for row in closed if float(row["net_pnl"] or 0) < 0)
    equity = mark_to_market(state)
    by_side = {}
    by_symbol = {}
    total_fees = 0.0
    total_slippage = 0.0
    for side in ("LONG", "SHORT"):
        side_rows = [row for row in closed if row["side"] == side]
        side_pnl = sum(float(row["net_pnl"] or 0) for row in side_rows)
        side_wins = sum(1 for row in side_rows if float(row["net_pnl"] or 0) > 0)
        by_side[side] = {
            "trades": len(side_rows),
            "net_pnl_usdt": round(side_pnl, 4),
            "wins": side_wins,
            "win_rate_percent": round(side_wins / len(side_rows) * 100, 2) if side_rows else 0
        }
    for symbol in state["symbols"]:
        rows = [row for row in closed if row["symbol"] == symbol]
        by_symbol[symbol] = {
            "trades": len(rows),
            "net_pnl_usdt": round(sum(float(row["net_pnl"] or 0) for row in rows), 4)
        }
    for row in closed:
        total_fees += float(row["fees"] or 0)
        total_slippage += float(row["slippage_cost"] or 0)
    equity_points = []
    if EQUITY_FILE.exists():
        with EQUITY_FILE.open(encoding="utf-8") as handle:
            equity_points = [float(row["equity_usdt"]) for row in csv.DictReader(handle)]
    if equity_points:
        equity_points.append(equity)
        peak = equity_points[0]
        max_drawdown = 0.0
        for point in equity_points:
            peak = max(peak, point)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak - point) / peak * 100)
    else:
        max_drawdown = 0.0
    summary = {
        "strategy": "Turtle Trading",
        "status": state["status"],
        "started_at": state["started_at"],
        "scheduled_end_at": state["scheduled_end_at"],
        "symbols": state["symbols"],
        "initial_capital_usdt": INITIAL_CAPITAL,
        "current_equity_usdt": round(equity, 4),
        "net_pnl_usdt": round(equity - INITIAL_CAPITAL, 4),
        "return_percent": round((equity / INITIAL_CAPITAL - 1) * 100, 4),
        "closed_trades": len(closed),
        "wins": wins,
        "losses": losses,
        "win_rate_percent": round(wins / len(closed) * 100, 2) if closed else 0,
        "profit_factor": round(gross_wins / gross_losses, 4) if gross_losses else None,
        "max_drawdown_percent": round(max_drawdown, 4),
        "total_fees_usdt": round(total_fees, 4),
        "estimated_slippage_cost_usdt": round(total_slippage, 4),
        "performance_by_side": by_side,
        "performance_by_symbol": by_symbol,
        "open_positions": {
            symbol: {
                "side": asset["position"]["side"],
                "entry_price": asset["position"]["entry_price"],
                "stop_price": asset["position"]["stop_price"]
            }
            for symbol, asset in state["assets"].items()
            if asset.get("position")
        },
        "assumptions": {
            "timeframe": "1Dutc",
            "entry_channel_days": ENTRY_DAYS,
            "exit_channel_days": EXIT_DAYS,
            "atr_period": ATR_PERIOD,
            "stop_distance": "2 x ATR(20), fixed from entry",
            "entry_exit_execution": "Intraday Donchian stop trigger; fill at channel level or daily open on a gap",
            "initial_capital_per_asset": ASSET_ALLOCATION,
            "target_assets": TARGET_ASSETS,
            "universe_validation": "Canonical instrument-ID base-asset match against live USDT spot markets, USDT linear swaps only, and non-crypto exclusions",
            "leverage": 1,
            "fee_per_side": FEE_RATE,
            "slippage_per_side": SLIPPAGE_RATE,
            "pyramiding": False,
            "ambiguous_same_day_double_breakout": "Skip both directions when daily high and low cross both entry channels",
            "live_orders": False
        }
    }
    ROOT.mkdir(parents=True, exist_ok=True)
    SUMMARY_FILE.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    append_csv(EQUITY_FILE, ["timestamp", "equity_usdt", "net_pnl_usdt", "open_positions"], {
        "timestamp": utc_now().isoformat(),
        "equity_usdt": round(equity, 4),
        "net_pnl_usdt": round(equity - INITIAL_CAPITAL, 4),
        "open_positions": len(summary["open_positions"])
    })
    return summary


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    state = load_state()
    if state is not None and state.get("universe_version") != UNIVERSE_VERSION:
        # Discard the invalid 10-asset preliminary run before starting the
        # corrected 50-crypto experiment; its ledgers must not contaminate results.
        for path in (STATE_FILE, TRADES_FILE, EQUITY_FILE, SUMMARY_FILE):
            if path.exists():
                path.unlink()
        state = None

    if state is None:
        symbols, ranking = select_top_symbols()
        started = utc_now()
        state = {
            "strategy": "Turtle Trading",
            "universe_version": UNIVERSE_VERSION,
            "target_assets": TARGET_ASSETS,
            "status": "RUNNING",
            "started_at": started.isoformat(),
            "started_ts": int(started.timestamp() * 1000),
            "scheduled_end_at": datetime.fromtimestamp(
                started.timestamp() + TEST_DAYS * 86400, timezone.utc
            ).isoformat(),
            "end_ts": int((started.timestamp() + TEST_DAYS * 86400) * 1000),
            "symbols": symbols,
            "universe_snapshot": ranking,
            "assets": {
                symbol: {
                    "position": None,
                    "pending": None,
                    "realized_pnl": 0.0,
                    "last_price": None,
                    "last_processed_ts": None
                }
                for symbol in symbols
            }
        }
        print("Initialized 30-day paper test:", ", ".join(symbols))

    if state["status"] != "RUNNING":
        print("Turtle test is already complete.")
        print(json.dumps(summarize(state), indent=2))
        return

    for symbol in state["symbols"]:
        candles = fetch_daily_candles(symbol)
        process_symbol(state, symbol, candles)
        time.sleep(0.15)

    if int(utc_now().timestamp() * 1000) >= state["end_ts"]:
        for symbol, asset in state["assets"].items():
            if asset.get("position"):
                price = float(asset.get("last_price") or asset["position"]["entry_price"])
                execute_exit(state, symbol, asset, price, int(utc_now().timestamp() * 1000), "TEST_END")
        state["status"] = "COMPLETED"

    save_state(state)
    summary = summarize(state)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
