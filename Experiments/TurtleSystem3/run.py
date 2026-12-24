"""System 3: unfiltered 20-day breakout, paper only.
Reuse System 1 sizing, exits, pyramiding and portfolio risk limits.
"""
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
sys.path.insert(0, str(Path("Experiments/TurtleIntraday")))
import run as intraday

def main():
    mod = intraday.load_system(1)
    mod.ROOT = Path("Data/TurtleSystem3")
    mod.STATE = mod.ROOT / "state.json"
    original_process = mod.process
    original_summary = mod.summary
    # Ignore the previous breakout outcome, including WIN and UNKNOWN.
    mod.entry_allowed = lambda previous_outcome, failsafe=False: True
    def process(s, symbol, candles):
        s["assets"][symbol]["shadow"] = None
        original_process(s, symbol, candles)
        s["assets"][symbol]["shadow"] = None
    def summary(s):
        result = original_summary(s)
        result["strategy"] = "System 3 Pure Breakout paper"
        result["notes"] = "No previous-outcome entry filter. System 1 risk limits, sizing and exits retained. No live orders."
        return result
    mod.process = process
    mod.summary = summary
    if not mod.STATE.exists():
        source = json.loads(Path("Data/TurtleSystem1/state.json").read_text())
        t = datetime.now(timezone.utc)
        s = {"started_at":t.isoformat(),"end_at":source["end_at"],
             "status":"RUNNING","cash":0,"trades":[],"events":[],
             "ambiguous":0,"peak":10000.0,"max_drawdown":0,
             "assets":{k:{"position":None,"shadow":None,"previous":"UNKNOWN",
                          "last":None,"price":0} for k in source["assets"]}}
        mod.save(s)
    intraday.load_system = lambda number: mod
    intraday.run(3)

if __name__ == "__main__":
    main()
