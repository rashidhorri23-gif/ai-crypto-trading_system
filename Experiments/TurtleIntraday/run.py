"""Minute-bar paper replay. No live orders. Daily channels exclude the current day."""
import importlib.util
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path("Experiments/Turtle")))
import run_turtle_paper as market

DAY = 86400000
MINUTE = 60000

def load_system(number):
    folder = Path("Experiments/TurtleSystem" + str(number))
    sys.path.insert(0, str(folder))
    spec = importlib.util.spec_from_file_location("system" + str(number), folder / "run.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def minutes(symbol, after, end):
    # OKX 'after' requests records older than the supplied timestamp.
    cursor = end + MINUTE
    found = {}
    while cursor > after + MINUTE:
        rows = market.api_get("/api/v5/market/history-candles", {
            "instId": symbol, "bar": "1m", "limit": "100", "after": str(cursor)
        })
        if not rows:
            break
        oldest = min(int(row[0]) for row in rows)
        if oldest >= cursor:
            raise RuntimeError("Pagination stalled: " + symbol)
        for row in rows:
            ts = int(row[0])
            if str(row[8]) == "1" and after < ts <= end:
                found[ts] = dict(ts=ts, open=float(row[1]), high=float(row[2]),
                                 low=float(row[3]), close=float(row[4]),
                                 volume=float(row[5]), confirm="1")
        cursor = oldest
    return [found[k] for k in sorted(found)]

def run(number):
    mod = load_system(number)
    s = json.loads(mod.STATE.read_text())
    if s["status"] != "RUNNING":
        return
    now = int(datetime.now(timezone.utc).timestamp() * 1000)
    end = int(datetime.fromisoformat(s["end_at"]).timestamp() * 1000)
    for symbol, a in s["assets"].items():
        daily = market.fetch_daily_candles(symbol)
        if not daily:
            raise RuntimeError("Missing daily history: " + symbol)
        # Initialize the cursor at deployment, never invent historical fills.
        if "minute_cursor" not in a:
            if a["last"] is None:
                mod.process(s, symbol, daily)
            a["minute_cursor"] = now // MINUTE * MINUTE - MINUTE
            a["last"] = a["minute_cursor"]
            a["price"] = daily[-1]["close"]
            continue
        cursor = a["minute_cursor"]
        bars = minutes(symbol, cursor, min(now, end))
        if bars and bars[0]["ts"] > cursor + MINUTE:
            raise RuntimeError("Minute history gap for " + symbol + "; backfill required")
        for bar in bars:
            if bar["ts"] != a["minute_cursor"] + MINUTE:
                raise RuntimeError("Non-contiguous minute data: " + symbol)
            day = bar["ts"] // DAY * DAY
            history = [c for c in daily if c["confirm"] == "1" and c["ts"] < day]
            if len(history) < 56:
                raise RuntimeError("Insufficient daily history: " + symbol)
            # Existing process uses the last element as the event bar, and
            # preceding daily bars for N and Donchian levels.
            mod.process(s, symbol, history + [bar])
            a["price"] = bar["close"]
            a["minute_cursor"] = bar["ts"]
        time.sleep(0.12)
    e = mod.equity(s)
    s["peak"] = max(s["peak"], e)
    s["max_drawdown"] = max(s["max_drawdown"], 100 * (s["peak"] - e) / s["peak"])
    if now >= end:
        for symbol, a in s["assets"].items():
            if a["position"]:
                mod.close(s, a, symbol, a["price"], end, "TEST_END")
        s["status"] = "COMPLETED"
    mod.save(s)
    print(json.dumps(mod.summary(s), indent=2))

if __name__ == "__main__":
    for number in (1, 2):
        run(number)
