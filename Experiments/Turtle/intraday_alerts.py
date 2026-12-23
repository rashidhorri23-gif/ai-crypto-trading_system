import json
import os
from pathlib import Path
from datetime import datetime, timezone
import requests

ROOT = Path("Data/Turtle")
LEDGER = ROOT / "intraday_alerts.json"
STATE = ROOT / "state.json"
BASE = "https://www.okx.com"

def get(path, params):
    r = requests.get(BASE + path, params=params, timeout=25)
    r.raise_for_status()
    data = r.json()
    if data.get("code") != "0":
        raise RuntimeError(str(data.get("msg")))
    return data["data"]

def send(text):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    r = requests.post("https://api.telegram.org/bot" + token + "/sendMessage",
                      json={"chat_id": chat, "text": text}, timeout=25)
    r.raise_for_status()
    if not r.json().get("ok"):
        raise RuntimeError("Telegram send failed")

def main():
    if not STATE.exists():
        return
    state = json.loads(STATE.read_text())
    now = datetime.now(timezone.utc)
    if state["status"] != "RUNNING" or now.timestamp() * 1000 >= state["end_ts"]:
        return
    ledger = json.loads(LEDGER.read_text()) if LEDGER.exists() else {}
    for symbol in state["symbols"]:
        asset = state["assets"][symbol]
        if asset.get("position"):
            continue
        rows = get("/api/v5/market/candles", {"instId": symbol, "bar": "1Dutc", "limit": "30"})
        closed = sorted((r for r in rows if r[8] == "1"), key=lambda r: int(r[0]))
        if len(closed) < 20:
            continue
        window = closed[-20:]
        upper = max(float(r[2]) for r in window)
        lower = min(float(r[3]) for r in window)
        ticker = get("/api/v5/market/ticker", {"instId": symbol})[0]
        price = float(ticker["last"])
        side = "LONG" if price > upper else "SHORT" if price < lower else None
        if not side:
            continue
        key = symbol + ":" + str(window[-1][0]) + ":" + side
        if key in ledger:
            continue
        level = upper if side == "LONG" else lower
        message = ("TURTLE INTRADAY BREAKOUT ALERT (not an executed trade)\n"
                   + symbol + " " + side + "\nLast: " + str(price)
                   + "\n20-day channel: " + str(level)
                   + "\nUTC: " + now.isoformat()
                   + "\nPaper daily ledger remains separate; verify price before any action.")
        send(message)
        ledger[key] = {"time": now.isoformat(), "price": price, "level": level}
        LEDGER.write_text(json.dumps(ledger, indent=2))
if __name__ == "__main__":
    main()
