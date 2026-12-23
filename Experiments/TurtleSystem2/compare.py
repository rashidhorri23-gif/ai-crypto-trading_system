"""Compare independent paper ledgers without modifying either."""
import json
from pathlib import Path
import os
import requests

def main():
    rows = {}
    for name in ("TurtleSystem1", "TurtleSystem2"):
        p = Path("Data") / name / "summary.json"
        if p.exists():
            rows[name] = json.loads(p.read_text())
    out = Path("Data/TurtleSystem1Comparison")
    out.mkdir(parents=True, exist_ok=True)
    (out / "system1_vs_system2.json").write_text(json.dumps(rows, indent=2))
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        raise RuntimeError("Telegram secrets are missing")
    lines = ["Turtle System 1 vs System 2 | PAPER"]
    for name, s in rows.items():
        lines.append(f"{name}: PnL {s['net_pnl']:.2f} USDT | Return {s['return_percent']:.2f}% | Closed {s['closed_trades']} | Open {s['open_positions']} | Win {s['win_rate']:.2f}%")
    r = requests.post("https://api.telegram.org/bot" + token + "/sendMessage", json={"chat_id":chat,"text":"\n".join(lines)}, timeout=25)
    r.raise_for_status()
    if not r.json().get("ok"):
        raise RuntimeError("Telegram rejected message")

if __name__ == "__main__":
    main()
