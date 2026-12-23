"""Paired historical filter experiment; no live orders or paper ledger changes."""
import json
from pathlib import Path
import run as engine

def main():
    source = json.loads(Path("Data/Turtle/state.json").read_text())
    symbols = source["symbols"]
    data = {s: [c for c in engine.market.fetch_daily_candles(s) if c["confirm"] == "1"] for s in symbols}
    if any(len(v) < 80 for v in data.values()):
        raise RuntimeError("Insufficient daily history for paired comparison")
    # Use common dates; preserve warmup history for each asset.
    dates = sorted(set.intersection(*(set(c["ts"] for c in v[70:]) for v in data.values())))
    if not dates:
        raise RuntimeError("No common test dates")
    start = dates[0]
    original = engine.entry_allowed
    results = {}
    for mode in ("filter_on", "filter_off"):
        engine.entry_allowed = original if mode == "filter_on" else lambda previous, failsafe=False: True
        state = {"started_at":str(start), "end_at":str(dates[-1]), "status":"RUNNING",
                 "cash":0.0,"trades":[],"events":[],"ambiguous":0,"peak":engine.CAPITAL,"max_drawdown":0,
                 "assets":{s:{"position":None,"shadow":None,"previous":"UNKNOWN","last":None,"price":0} for s in symbols}}
        for s in symbols:
            warm = [c for c in data[s] if c["ts"] < start]
            engine.process(state,s,warm)
        for day in dates:
            for s in symbols:
                candles = [c for c in data[s] if c["ts"] <= day]
                engine.process(state,s,candles)
            e = engine.equity(state)
            state["peak"] = max(state["peak"],e)
            state["max_drawdown"] = max(state["max_drawdown"],100*(state["peak"]-e)/state["peak"])
        for s,a in state["assets"].items():
            if a["position"]:
                engine.close(state,a,s,a["price"],dates[-1],"TEST_END")
        state["status"] = "COMPLETED"
        results[mode] = engine.summary(state)
        results[mode]["trades"] = state["trades"]
    engine.entry_allowed = original
    out = {"start_utc_ms":dates[0],"end_utc_ms":dates[-1],"days":len(dates),
           "symbols":symbols,"results":results,
           "limitations":"Historical daily OHLC approximation; common dates, sequential symbol processing, no funding; not a forward test."}
    path = Path("Data/TurtleFilterComparison")
    path.mkdir(parents=True,exist_ok=True)
    (path/"report.json").write_text(json.dumps(out,indent=2))
    print(json.dumps({k:{a:b for a,b in v.items() if a!="trades"} for k,v in results.items()},indent=2))

if __name__ == "__main__":
    main()
