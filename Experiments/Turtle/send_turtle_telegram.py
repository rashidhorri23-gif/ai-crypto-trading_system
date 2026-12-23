import csv
import html
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path("Data/Turtle")
SUMMARY_FILE = ROOT / "summary.json"
STATE_FILE = ROOT / "state.json"
TRADES_FILE = ROOT / "trades.csv"
NOTIFY_STATE_FILE = ROOT / "telegram_state.json"
EVENT_LOG_FILE = ROOT / "telegram_events.csv"
API_TIMEOUT = 20


def load_json(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def read_trades():
    if not TRADES_FILE.exists():
        return []
    with TRADES_FILE.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def send_message(token, chat_id, message):
    response = requests.post(
        "https://api.telegram.org/bot" + token + "/sendMessage",
        json={"chat_id": chat_id, "text": message, "parse_mode": "HTML", "disable_web_page_preview": True},
        timeout=API_TIMEOUT
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError("Telegram API rejected message: " + str(payload))
    return payload["result"]["message_id"]


def append_event(event_type, symbol, side, event_time, details, message_id):
    ROOT.mkdir(parents=True, exist_ok=True)
    exists = EVENT_LOG_FILE.exists()
    with EVENT_LOG_FILE.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "logged_at_utc", "event_type", "symbol", "side", "event_time_utc", "details", "telegram_message_id"
        ])
        if not exists:
            writer.writeheader()
        writer.writerow({
            "logged_at_utc": datetime.now(timezone.utc).isoformat(),
            "event_type": event_type,
            "symbol": symbol,
            "side": side,
            "event_time_utc": event_time,
            "details": details,
            "telegram_message_id": message_id
        })


def trade_key(symbol, side, entry_time):
    return "|".join((symbol, side, entry_time))


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError(
            "Telegram notifications are not configured. Add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID "
            "as GitHub Actions repository secrets."
        )

    summary = load_json(SUMMARY_FILE, {})
    state = load_json(STATE_FILE, {})
    notify_state = load_json(NOTIFY_STATE_FILE, {
        "notified_open": [],
        "notified_closed": [],
        "last_daily_report_date": None
    })
    notified_open = set(notify_state.get("notified_open", []))
    notified_closed = set(notify_state.get("notified_closed", []))
    trades = read_trades()

    # Notify every newly opened position, including positions that opened and
    # closed between scheduled runs (those are recovered from the trade ledger).
    for trade in trades:
        symbol = trade.get("symbol", "")
        side = trade.get("side", "")
        entry_time = trade.get("entry_time", "")
        key = trade_key(symbol, side, entry_time)
        if key not in notified_open:
            message = (
                "🐢 <b>Turtle Trading | معامله جدید</b>\n"
                f"ارز: <b>{html.escape(symbol)}</b>\n"
                f"جهت: <b>{html.escape(side)}</b>\n"
                f"قیمت ورود: <code>{html.escape(trade.get('entry_price', ''))}</code>\n"
                f"زمان ورود: {html.escape(entry_time)}\n"
                "وضعیت: معامله در دفتر ثبت معاملات شناسایی شد."
            )
            message_id = send_message(token, chat_id, message)
            append_event("OPEN", symbol, side, entry_time, "entry_price=" + trade.get("entry_price", ""), message_id)
            notified_open.add(key)

    current_positions = state.get("assets", {})
    for symbol, asset in current_positions.items():
        position = asset.get("position")
        if not position:
            continue
        side = position.get("side", "")
        entry_time = position.get("entry_time", "")
        key = trade_key(symbol, side, entry_time)
        if key in notified_open:
            continue
        entry_price = position.get("entry_price", "")
        stop_price = position.get("stop_price", "")
        message = (
            "🐢 <b>Turtle Trading | معامله جدید باز شد</b>\n"
            f"ارز: <b>{html.escape(symbol)}</b>\n"
            f"جهت: <b>{html.escape(side)}</b>\n"
            f"قیمت ورود: <code>{entry_price}</code>\n"
            f"حد ضرر اولیه: <code>{stop_price}</code>\n"
            f"زمان ورود: {html.escape(entry_time)}\n"
            "حساب: آزمایشی؛ بدون سفارش واقعی"
        )
        message_id = send_message(token, chat_id, message)
        append_event("OPEN", symbol, side, entry_time, f"entry_price={entry_price};stop_price={stop_price}", message_id)
        notified_open.add(key)

    # Notify and log every newly closed trade.
    for trade in trades:
        symbol = trade.get("symbol", "")
        side = trade.get("side", "")
        entry_time = trade.get("entry_time", "")
        key = trade_key(symbol, side, entry_time)
        if key in notified_closed:
            continue
        if key not in notified_open:
            message = (
                "🐢 <b>Turtle Trading | معامله بازشده و بسته‌شده</b>\n"
                f"ارز: <b>{html.escape(symbol)}</b> | جهت: <b>{html.escape(side)}</b>\n"
                f"ورود: <code>{html.escape(trade.get('entry_price', ''))}</code>\n"
                f"زمان ورود: {html.escape(entry_time)}"
            )
            message_id = send_message(token, chat_id, message)
            append_event("OPEN", symbol, side, entry_time, "entry_price=" + trade.get("entry_price", ""), message_id)
            notified_open.add(key)

        pnl = float(trade.get("net_pnl") or 0)
        close_message = (
            "🐢 <b>Turtle Trading | معامله بسته شد</b>\n"
            f"ارز: <b>{html.escape(symbol)}</b> | جهت: <b>{html.escape(side)}</b>\n"
            f"ورود: <code>{html.escape(trade.get('entry_price', ''))}</code>\n"
            f"خروج: <code>{html.escape(trade.get('exit_price', ''))}</code>\n"
            f"نتیجه خالص: <b>{pnl:+.4f} USDT</b>\n"
            f"علت خروج: {html.escape(trade.get('exit_reason', ''))}\n"
            f"زمان خروج: {html.escape(trade.get('exit_time', ''))}"
        )
        message_id = send_message(token, chat_id, close_message)
        append_event("CLOSE", symbol, side, trade.get("exit_time", ""), f"net_pnl={pnl:.6f};reason={trade.get('exit_reason', '')}", message_id)
        notified_closed.add(key)

    today = datetime.now(timezone.utc).date().isoformat()
    if notify_state.get("last_daily_report_date") != today:
        positions = summary.get("open_positions", {})
        report = (
            "📊 <b>Turtle Trading | گزارش روزانه</b>\n"
            f"وضعیت تست: <b>{html.escape(str(summary.get('status', 'UNKNOWN')))}</b>\n"
            f"سرمایه اولیه: <b>{summary.get('initial_capital_usdt', 0):,.2f} USDT</b>\n"
            f"ارزش فعلی حساب: <b>{summary.get('current_equity_usdt', 0):,.2f} USDT</b>\n"
            f"سود/زیان خالص: <b>{summary.get('net_pnl_usdt', 0):+,.4f} USDT</b>\n"
            f"بازدهی: <b>{summary.get('return_percent', 0):+.4f}%</b>\n"
            f"معاملات بسته‌شده: <b>{summary.get('closed_trades', 0)}</b>\n"
            f"برد / باخت: <b>{summary.get('wins', 0)} / {summary.get('losses', 0)}</b>\n"
            f"Win Rate: <b>{summary.get('win_rate_percent', 0):.2f}%</b>\n"
            f"Profit Factor: <b>{summary.get('profit_factor') if summary.get('profit_factor') is not None else 'N/A'}</b>\n"
            f"حداکثر افت سرمایه: <b>{summary.get('max_drawdown_percent', 0):.2f}%</b>\n"
            f"معاملات باز: <b>{len(positions)}</b>\n"
            f"کارمزد ثبت‌شده: <b>{summary.get('total_fees_usdt', 0):.4f} USDT</b>\n"
            f"لغزش تخمینی: <b>{summary.get('estimated_slippage_cost_usdt', 0):.4f} USDT</b>\n"
            "حساب آزمایشی است؛ هیچ سفارش واقعی ارسال نمی‌شود."
        )
        if positions:
            report += "\n\n<b>معاملات باز:</b>"
            for symbol, position in positions.items():
                report += (
                    f"\n• {html.escape(symbol)} {html.escape(position.get('side', ''))}"
                    f" | ورود: {position.get('entry_price', 0)}"
                    f" | حد ضرر: {position.get('stop_price', 0)}"
                )
        send_message(token, chat_id, report)
        notify_state["last_daily_report_date"] = today

    notify_state["notified_open"] = sorted(notified_open)
    notify_state["notified_closed"] = sorted(notified_closed)
    ROOT.mkdir(parents=True, exist_ok=True)
    NOTIFY_STATE_FILE.write_text(json.dumps(notify_state, indent=2), encoding="utf-8")
    print("Telegram notifications and daily report completed.")


if __name__ == "__main__":
    main()
