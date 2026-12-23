import json
import os
from pathlib import Path
import requests

ROOT = Path("Data/TurtleSystem1")
STATE = ROOT / "state.json"
SENT = ROOT / "telegram_sent.json"

def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        raise RuntimeError("Telegram secrets are missing")
    state = json.loads(STATE.read_text())
    summary = json.loads((ROOT / "summary.json").read_text())
    sent = json.loads(SENT.read_text()) if SENT.exists() else {"count": 0}
    events = state.get("events", [])
    def send(message):
        response = requests.post("https://api.telegram.org/bot" + token + "/sendMessage",
                                 json={"chat_id":chat,"text":message}, timeout=25)
        response.raise_for_status()
        if not response.json().get("ok"):
            raise RuntimeError("Telegram rejected message")
    for event in events[sent["count"]:]:
        send("Turtle System 1 PAPER\n" + json.dumps(event))
        sent["count"] += 1
        SENT.write_text(json.dumps(sent))
    send("Turtle System 1 PAPER report\nEquity: %.2f USDT\nNet PnL: %.2f USDT\nClosed: %s\nOpen: %s\nWin rate: %.2f%%\nStatus: %s" %
         (summary["equity"], summary["net_pnl"], summary["closed_trades"], summary["open_positions"], summary["win_rate"], summary["status"]))

if __name__ == "__main__":
    main()
