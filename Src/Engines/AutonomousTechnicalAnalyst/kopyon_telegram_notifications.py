"""Send deduplicated Kopyon copy-trading alerts to Telegram."""

import json
import os
from pathlib import Path

import requests

ACTIVITY_REPORT = Path("Data/Reports/KopyonTop10Watcher/kopyon_trader_activity_history.json")
WATCH_REPORT = Path("Data/Reports/KopyonTop10Watcher/kopyon_top10_position_watch.json")
STATE_PATH = Path("Data/Signals/KopyonTelegramNotificationState.json")
API_BASE = "https://api.telegram.org"


def _load(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _event_message(event, changed=False):
    action = "به‌روزرسانی معامله" if changed else "معامله جدید"
    return (
        f"🔔 کپی‌تریدینگ Kopyon | {action}\n"
        f"تریدر: {event.get('trader_name') or event.get('trader_id')}\n"
        f"صرافی: {event.get('source')}\n"
        f"نماد: {event.get('symbol')} | جهت: {event.get('side')}\n"
        f"وضعیت: {event.get('status')}\n"
        f"ورود: {event.get('entry_price')} | خروج: {event.get('close_price')}\n"
        f"PnL: {event.get('pnl')} {event.get('pnl_currency')} ({event.get('pnl_basis')})"
    )


def build_notifications(activity, watch):
    state = _load(STATE_PATH, {"sent_event_keys": [], "sent_alert_keys": []})
    sent_events = set(state.get("sent_event_keys", []))
    sent_alerts = set(state.get("sent_alert_keys", []))
    sent_paper = set(state.get("sent_paper_keys", []))
    notifications = []
    new_event_keys = []
    new_alert_keys = []

    for trader in activity.get("traders", []):
        for event in trader.get("events", []):
            key = event.get("event_key")
            if not key or key in sent_events:
                continue
            is_new = bool(event.get("new_since_tracking_started"))
            changed = bool(event.get("updated_at"))
            if not (is_new or changed):
                continue
            notifications.append((key, _event_message(event, changed=not is_new)))
            new_event_keys.append(key)

    for trader in watch.get("traders", []):
        for alert in trader.get("alerts", []):
            key = "|".join(str(alert.get(field, "")) for field in (
                "symbol", "side"
            ))
            key = f"{trader.get('source')}:{trader.get('trader_id')}:{key}"
            if key in sent_alerts:
                continue
            message = (
                "⚠️ هشدار پوزیشن باز زیان‌ده در کپی‌تریدینگ\n"
                f"تریدر: {trader.get('name') or trader.get('trader_id')}\n"
                f"صرافی: {trader.get('source')}\n"
                f"{alert.get('symbol')} {alert.get('side')} | "
                f"ROI: {alert.get('roi_percent')}% | "
                f"اهرم: {alert.get('leverage')}x"
            )
            notifications.append((key, message))
            new_alert_keys.append(key)

    summary = watch.get("summary", {})
    paper_open_key = f"paper-open:{watch.get('generated_at')}"
    if summary.get("paper_trades_opened_this_run", 0) and paper_open_key not in sent_paper:
        notifications.append((
            paper_open_key,
            f"🧪 Paper Trading: {summary['paper_trades_opened_this_run']} معامله شبیه‌سازی‌شده جدید باز شد."
        ))
    paper_close_key = f"paper-close:{watch.get('generated_at')}"
    if summary.get("paper_trades_closed_this_run", 0) and paper_close_key not in sent_paper:
        notifications.append((
            paper_close_key,
            f"🧪 Paper Trading: {summary['paper_trades_closed_this_run']} معامله شبیه‌سازی‌شده بسته شد."
        ))

    return notifications, state, new_event_keys, new_alert_keys


def send_message(token, chat_id, message):
    response = requests.post(
        f"{API_BASE}/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": message, "disable_web_page_preview": True},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram rejected Kopyon notification: {payload}")


def main():
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID secrets are required.")
    activity = _load(ACTIVITY_REPORT, {})
    watch = _load(WATCH_REPORT, {})
    notifications, state, event_keys, alert_keys = build_notifications(activity, watch)

    delivered = 0
    for key, message in notifications:
        send_message(token, chat_id, message)
        delivered += 1
        if key.startswith("paper-"):
            state.setdefault("sent_paper_keys", []).append(key)
        elif key in event_keys:
            state.setdefault("sent_event_keys", []).append(key)
        elif key in alert_keys:
            state.setdefault("sent_alert_keys", []).append(key)

    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Kopyon Telegram notifications delivered: {delivered}")


if __name__ == "__main__":
    main()
