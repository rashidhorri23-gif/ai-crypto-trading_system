"""Independent A/B paper comparison. No live orders."""
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
import run as engine

ROOT = Path("Data/TurtleSystem1Comparison")
CAPITAL = engine.CAPITAL

def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    file = ROOT / "state.json"
    if file.exists():
        states = json.loads(file.read_text())
    else:
        source = json.loads(Path("Data/Turtle/state.json").read_text())
        t = datetime.now(timezone.utc)
        def initial():
            return {"started_at":t.isoformat(),"end_at":(t+timedelta(days=30)).isoformat(),
                    "status":"RUNNING","cash":0,"trades":[],"events":[],"ambiguous":0,
                    "peak":CAPITAL,"max_drawdown":0,
                    "assets":{k:{"position":None,"shadow":None,"previous":"UNKNOWN","last":None,"price":0} for k in source["symbols"]}}
        states = {"A":initial(),"B":initial()}
    if all(s["status"] == "COMPLETED" for s in states.values()):
        print((ROOT / "summary.json").read_text())
        return
    original = engine.entry_allowed
    cache = {}
    try:
        for label,s in states.items():
            if s["status"] != "RUNNING":
                continue
            engine.entry_allowed = original if label == "A" else lambda previous, failsafe=False: True
            for symbol in s["assets"]:
                if symbol not in cache:
                    cache[symbol] = engine.market.fetch_daily_candles(symbol)
                engine.process(s,symbol,cache[symbol])
            e = engine.equity(s)
            s["peak"] = max(s["peak"],e)
            s["max_drawdown"] = max(s["max_drawdown"],100*(s["peak"]-e)/s["peak"])
            if datetime.now(timezone.utc) >= datetime.fromisoformat(s["end_at"]):
                for symbol,a in s["assets"].items():
                    if a["position"]:
                        engine.close(s,a,symbol,a["price"],int(datetime.now(timezone.utc).timestamp()*1000),"TEST_END")
                s["status"] = "COMPLETED"
    finally:
        engine.entry_allowed = original
    result = {"A":engine.summary(states["A"]),"B":engine.summary(states["B"]),
              "A_rule":"Previous breakout LOSS or 55-day failsafe",
              "B_rule":"20-day breakout without previous WIN filter",
              "notes":"Separate 30-day paper comparison; daily OHLC, same data and costs; no live orders."}
    file.write_text(json.dumps(states,indent=2))
    (ROOT / "summary.json").write_text(json.dumps(result,indent=2))
    print(json.dumps(result,indent=2))

if __name__ == "__main__":
    main()
