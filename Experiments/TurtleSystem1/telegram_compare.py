"""Report the A/B paper comparison to Telegram."""
import json
import os
from pathlib import Path
import requests

def main():
    data = json.loads(Path("Data/TurtleSystem1Comparison/summary.json").read_text())
    lines = ["Turtle System 1 | A/B PAPER comparison"]
    for key, name in (("A","WIN filter"),("B","No WIN filter")):
        s = data[key]
        pf = s["profit_factor"]
        lines.append(f'{key}: {name} | PnL {s["net_pnl"]:.2f} USDT | Return {s["return_percent"]:.2f}% | Closed {s["closed_trades"]} | Win {s["win_rate"]:.2f}% | PF {pf if pf is not None else "N/A"} | Max DD {s["max_drawdown_percent"]:.2f}% | Open {s["open_positions"]}')
    token = os.environ.get("TELEGRAM_BOT_TOKEN","").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID","").strip()
    if not token or not chat:
        raise RuntimeError("Telegram secrets are missing")
    response = requests.post("https://api.telegram.org/bot" + token + "/sendMessage",
                             json={"chat_id":chat,"text":"\n".join(lines)},timeout=25)
    response.raise_for_status()
    if not response.json().get("ok"):
        raise RuntimeError("Telegram rejected message")

if __name__ == "__main__":
    main()
