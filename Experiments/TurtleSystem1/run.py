"""Daily OHLC System 1 paper simulation. Separate ledger; no live orders."""
import json
from pathlib import Path
from datetime import datetime, timezone, timedelta
from core import Position, Unit, unit_quantity, entry_allowed, can_add, add_unit, exit_reason, shadow_outcome
import sys
sys.path.insert(0, str(Path("Experiments/Turtle")))
import run_turtle_paper as market

ROOT = Path("Data/TurtleSystem1")
STATE = ROOT / "state.json"
FEE = 0.0005
SLIP = 0.0002
CAPITAL = 10000.0

def now():
    return datetime.now(timezone.utc)

def save(s):
    ROOT.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s, indent=2), encoding="utf-8")
    (ROOT / "summary.json").write_text(json.dumps(summary(s), indent=2), encoding="utf-8")

def position(p):
    return Position(p["side"], p["n"], [Unit(**u) for u in p["units"]])

def pack(p):
    return {"side": p.side, "n": p.n, "units": [vars(u) for u in p.units]}

def equity(s):
    return CAPITAL + s["cash"] + sum(
        p["side"] * u["qty"] * (a["price"] - u["entry"]) - u["entry_fee"]
        for a in s["assets"].values() if (p := a["position"])
        for u in p["units"])

def close(s, a, symbol, raw, ts, reason):
    p = a["position"]
    side = p["side"]
    fill = raw * (1 - side * SLIP)
    net = 0.0
    for u in p["units"]:
        net += side * u["qty"] * (fill - u["entry"]) - fill * u["qty"] * FEE - u["entry_fee"]
    s.setdefault("events", []).append({"type":"EXIT","symbol":symbol,"side":side,"ts":ts,"price":fill,"net":net,"reason":reason})
    s["cash"] += net
    s["trades"].append({"symbol": symbol, "side": side, "exit_ts": ts, "net": net, "reason": reason, "units": len(p["units"])})
    a["position"] = None

def summary(s):
    rows = s["trades"]
    wins = sum(t["net"] > 0 for t in rows)
    profit = sum(max(0, t["net"]) for t in rows)
    loss = -sum(min(0, t["net"]) for t in rows)
    e = equity(s)
    return {"strategy": "Turtle System 1 daily OHLC paper", "started_at": s["started_at"],
            "end_at": s["end_at"], "status": s["status"], "equity": e, "net_pnl": e-CAPITAL,
            "return_percent": (e/CAPITAL-1)*100, "closed_trades": len(rows),
            "win_rate": 100*wins/len(rows) if rows else 0, "profit_factor": profit/loss if loss else None,
            "open_positions": sum(a["position"] is not None for a in s["assets"].values()),
            "max_drawdown_percent": s["max_drawdown"], "ambiguous_bars": s["ambiguous"],
            "notes": "Daily OHLC approximation; conservative common correlation group (6 units); no funding; no live orders."}

def process(s, symbol, candles):
    a = s["assets"][symbol]
    atr = market.atr_series(candles)
    complete = [i for i,c in enumerate(candles) if c["confirm"] == "1"]
    if not complete:
        raise ValueError("No completed candles")
    if a["last"] is None or (a["previous"] == "UNKNOWN" and a["shadow"] is None and a["position"] is None):
        a["last"] = candles[complete[-1]]["ts"]
        a["price"] = candles[complete[-1]]["close"]
        # Initialize the previous-breakout filter from completed history.
        for j in complete:
            if j < 55 or not atr[j-1]:
                continue
            c = candles[j]
            hi, lo = market.channel_levels(candles,j,20)
            h10,l10 = market.channel_levels(candles,j,10)
            sh = a["shadow"]
            if sh:
                side = sh["side"]
                adverse = c["low"] if side == 1 else c["high"]
                favorable = c["high"] if side == 1 else c["low"]
                out = shadow_outcome(side,sh["entry"],sh["n"],adverse,l10,h10)
                if out is None:
                    out = shadow_outcome(side,sh["entry"],sh["n"],favorable,l10,h10)
                if out:
                    a["previous"] = out
                    a["shadow"] = None
                continue
            up, down = c["high"] >= hi, c["low"] <= lo
            if up != down:
                side = 1 if up else -1
                raw = max(c["open"],hi) if up else min(c["open"],lo)
                a["shadow"] = {"side":side,"entry":raw,"n":atr[j-1]}
        return
    for i in complete:
        c = candles[i]
        if c["ts"] <= a["last"] or i < 55 or not atr[i-1]:
            continue
        hi, lo = market.channel_levels(candles,i,20)
        h55,l55 = market.channel_levels(candles,i,55)
        h10,l10 = market.channel_levels(candles,i,10)
        n = atr[i-1]
        a["price"] = c["open"]
        # Shadow tracks every eligible breakout, including skipped signals.
        sh = a["shadow"]
        if sh:
            side = sh["side"]
            adverse = c["low"] if side == 1 else c["high"]
            favorable = c["high"] if side == 1 else c["low"]
            out = shadow_outcome(side,sh["entry"],sh["n"],adverse,l10,h10)
            if out is None:
                out = shadow_outcome(side,sh["entry"],sh["n"],favorable,l10,h10)
            if out:
                a["previous"] = out
                a["shadow"] = None
        p = a["position"]
        if p:
            side = p["side"]
            levels = [(u["stop"],"STOP") for u in p["units"]]
            levels.append((l10 if side == 1 else h10,"CHANNEL_10"))
            level, reason = (max(levels) if side == 1 else min(levels))
            hit = c["low"] <= level if side == 1 else c["high"] >= level
            if hit:
                raw = min(c["open"],level) if side == 1 else max(c["open"],level)
                close(s,a,symbol,raw,c["ts"],reason)
            else:
                obj = position(p)
                groups = {k:"ALL" for k in s["assets"]}
                positions = {k:position(v["position"]) for k,v in s["assets"].items() if v["position"]}
                while len(obj.units)<4 and can_add(side,symbol,positions,groups,groups):
                    level = obj.units[-1].entry + side*0.5*obj.n
                    if not (c["high"] >= level if side == 1 else c["low"] <= level):
                        break
                    raw = max(c["open"],level) if side == 1 else min(c["open"],level)
                    fill = raw*(1+side*SLIP)
                    add_unit(obj,fill,equity(s))
                    p2 = pack(obj)
                    for j,u in enumerate(p2["units"]):
                        u["entry_fee"] = p["units"][j]["entry_fee"] if j<len(p["units"]) else fill*u["qty"]*FEE
                    s.setdefault("events", []).append({"type":"ADD","symbol":symbol,"side":side,"ts":c["ts"],"price":fill})
                    a["position"] = p = p2
                    positions[symbol] = obj
        else:
            long_hit,short_hit = c["high"] >= hi,c["low"] <= lo
            if long_hit and short_hit:
                s["ambiguous"] += 1
            elif long_hit or short_hit:
                side = 1 if long_hit else -1
                level = hi if side == 1 else lo
                raw = max(c["open"],level) if side == 1 else min(c["open"],level)
                previous = a["previous"]
                allowed = entry_allowed(previous,False)
                failsafe = c["high"] >= h55 if side == 1 else c["low"] <= l55
                if a["shadow"] is None:
                    a["shadow"] = {"side":side,"entry":raw,"n":n}
                    if allowed or failsafe:
                        groups = {k:"ALL" for k in s["assets"]}
                        positions = {k:position(v["position"]) for k,v in s["assets"].items() if v["position"]}
                        if can_add(side,symbol,positions,groups,groups):
                            obj = Position(side,n)
                            fill = raw*(1+side*SLIP)
                            add_unit(obj,fill,equity(s))
                            p = pack(obj)
                            p["units"][0]["entry_fee"] = fill*p["units"][0]["qty"]*FEE
                            a["position"] = p
                            s.setdefault("events", []).append({"type":"ENTRY","symbol":symbol,"side":side,"ts":c["ts"],"price":fill})
                            stop = p["units"][0]["stop"]
                            if (c["low"] <= stop if side == 1 else c["high"] >= stop):
                                close(s,a,symbol,stop,c["ts"],"SAME_BAR_STOP")
        a["price"] = c["close"]
        a["last"] = c["ts"]
    a["price"] = candles[complete[-1]]["close"]

def main():
    if STATE.exists():
        s = json.loads(STATE.read_text())
    else:
        source = json.loads(Path("Data/Turtle/state.json").read_text())
        t = now()
        s = {"started_at":t.isoformat(),"end_at":(t+timedelta(days=30)).isoformat(),
             "status":"RUNNING","cash":0,"trades":[],"events":[],"ambiguous":0,"peak":CAPITAL,"max_drawdown":0,
             "assets":{k:{"position":None,"shadow":None,"previous":"UNKNOWN","last":None,"price":0} for k in source["symbols"]}}
    if s["status"] != "RUNNING":
        print(json.dumps(summary(s))); return
    for symbol in s["assets"]:
        process(s,symbol,market.fetch_daily_candles(symbol))
    e = equity(s)
    s["peak"] = max(s["peak"],e)
    s["max_drawdown"] = max(s["max_drawdown"],100*(s["peak"]-e)/s["peak"])
    if now() >= datetime.fromisoformat(s["end_at"]):
        for symbol,a in s["assets"].items():
            if a["position"]:
                close(s,a,symbol,a["price"],int(now().timestamp()*1000),"TEST_END")
        s["status"] = "COMPLETED"
    save(s)
    print(json.dumps(summary(s),indent=2))

if __name__ == "__main__":
    main()
