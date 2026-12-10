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
    action = "به‌روزرسانی رکورد تاریخچه" if changed else "رکورد جدید در تاریخچه"
    return (
        f"📚 کپی‌تریدینگ Kopyon | {action}\n"
        "نوع پیام: گزارش تاریخچه معاملات؛ به معنی سیگنال ورود یا باز شدن معامله در Paper Trading نیست.\n"
        f"تریدر: {event.get('trader_name') or event.get('trader_id')}\n"
        f"صرافی: {event.get('source')}\n"
        f"نماد: {event.get('symbol')} | جهت: {event.get('side')}\n"
        f"وضعیت: {event.get('status') or 'نامشخص'}\n"
        f"ورود: {event.get('entry_price') if event.get('entry_price') is not None else 'ناموجود'} | "
        f"خروج: {event.get('close_price') if event.get('close_price') is not None else 'ناموجود'}\n"
        f"PnL: {event.get('pnl') if event.get('pnl') is not None else 'ناموجود'} "
        f"{event.get('pnl_currency') or ''} ({event.get('pnl_basis') or 'نامشخص'})"
    )


def build_notifications(activity, watch):
    state = _load(STATE_PATH, {
        "sent_event_keys": [], "sent_alert_keys": [], "sent_signal_keys": [], "sent_paper_keys": [], "sent_adoption_keys": [], "sent_diagnostic_keys": []
    })
    sent_events = set(state.get("sent_event_keys", []))
    sent_alerts = set(state.get("sent_alert_keys", []))
    sent_signals = set(state.get("sent_signal_keys", []))
    sent_paper = set(state.get("sent_paper_keys", []))
    sent_adoptions = set(state.get("sent_adoption_keys", []))
    notifications = []
    new_event_keys = []
    new_alert_keys = []
    new_signal_keys = []
    new_paper_keys = []
    new_adoption_keys = []

    activity_generated_at = activity.get("generated_at")
    for trader in activity.get("traders", []):
        for event in trader.get("events", []):
            key = event.get("event_key")
            if not key or key in sent_events:
                continue
            is_new = bool(event.get("new_since_tracking_started"))
            changed_this_poll = bool(
                event.get("updated_at")
                and event.get("updated_at") == activity_generated_at
            )
            if not (is_new or changed_this_poll):
                continue
            notifications.append((key, _event_message(event, changed=not is_new)))
            new_event_keys.append(key)

    for trader in watch.get("traders", []):
        for position in trader.get("positions", []):
            if not position.get("entry_candidate"):
                continue
            identity = position.get("position_id") or (
                f"{position.get('symbol', '')}|{position.get('side', '')}|{position.get('opened_at', '')}"
            )
            key = f"{trader.get('source')}:{trader.get('trader_id')}:{identity}"
            if key in sent_signals:
                continue
            action = position.get("paper_trade_action") or "CANDIDATE"
            message = (
                "📌 سیگنال کپی‌تریدینگ واجد شرایط ورود\n"
                f"تریدر: {trader.get('name') or trader.get('trader_id')}\n"
                f"صرافی: {trader.get('source')}\n"
                f"{position.get('symbol')} {position.get('side')} | "
                f"ROI تریدر: {position.get('roi_percent')}% | "
                f"اهرم: {position.get('leverage')}x\n"
                f"وضعیت Paper Trading: {action}\n"
                f"قیمت مرجع OKX: {position.get('paper_trade_entry_price') or position.get('mark_price')}"
            )
            notifications.append((key, message))
            new_signal_keys.append(key)

    for trader in watch.get("traders", []):
        for position in trader.get("positions", []):
            if not position.get("paper_adoption_candidate") or position.get("paper_trade_action") != "PAPER_LOSS_POSITION_ADOPTED":
                continue
            identity = position.get("position_id") or (
                f"{position.get('symbol', '')}|{position.get('side', '')}|{position.get('opened_at', '')}"
            )
            key = f"{trader.get('source')}:{trader.get('trader_id')}:{identity}:paper-loss-adoption-v1"
            if key in sent_adoptions:
                continue
            message = (
                "🧪 Paper Trading | پوزیشن باز زیان‌ده پذیرفته شد\n"
                f"تریدر: {trader.get('name') or trader.get('trader_id')}\n"
                f"صرافی: {trader.get('source')}\n"
                f"{position.get('symbol')} {position.get('side')} | اهرم: {position.get('leverage')}x\n"
                f"ROI تریدر هنگام پذیرش: {position.get('roi_percent')}%\n"
                f"قیمت ورود شبیه‌سازی: {position.get('paper_trade_entry_price')} (OKX Mark)\n"
                "محاسبه عملکرد Paper از همین قیمت شروع می‌شود؛ زیان قبلی تریدر منتقل نشده است.\n"
                "فقط شبیه‌سازی؛ هیچ سفارش واقعی ارسال نشده است."
            )
            notifications.append((key, message))
            new_adoption_keys.append(key)

    for trader in watch.get("traders", []):
        for alert in trader.get("alerts", []):
            position_identity = alert.get("position_id") or (
                f"{alert.get('symbol', '')}|{alert.get('side', '')}|{alert.get('opened_at', '')}"
            )
            key = f"{trader.get('source')}:{trader.get('trader_id')}:{position_identity}:prices-v2"
            if key in sent_alerts:
                continue
            message = (
                "⚠️ هشدار پوزیشن باز زیان‌ده در کپی‌تریدینگ\n"
                f"تریدر: {trader.get('name') or trader.get('trader_id')}\n"
                f"صرافی: {trader.get('source')}\n"
                f"{alert.get('symbol')} {alert.get('side')} | "
                f"ROI: {alert.get('roi_percent')}% | "
                f"اهرم: {alert.get('leverage')}x\n"
                f"نقطه ورود تریدر: {alert.get('entry_price') if alert.get('entry_price') is not None else 'ناموجود'}\n"
                f"قیمت فعلی (Mark): {alert.get('mark_price') if alert.get('mark_price') is not None else 'ناموجود'}"
            )
            notifications.append((key, message))
            new_alert_keys.append(key)

    summary = watch.get("summary", {})
    activity_summary = activity.get("summary", {})
    watch_api_errors = int(summary.get("api_errors") or 0)
    activity_api_errors = int(activity_summary.get("api_errors") or 0)
    if watch_api_errors or activity_api_errors:
        generated_at = watch.get("generated_at") or activity.get("generated_at") or "unknown"
        diagnostic_key = f"api-scan-error:{generated_at}:{watch_api_errors}:{activity_api_errors}"
        if diagnostic_key not in set(state.get("sent_diagnostic_keys", [])):
            notifications.append((
                diagnostic_key,
                "🚨 هشدار اتصال Kopyon | اسکن ناقص است\n"
                f"خطای API در بررسی پوزیشن‌ها: {watch_api_errors} تریدر\n"
                f"خطای API در تاریخچه معاملات: {activity_api_errors} تریدر\n"
                "هیچ سیگنال جدیدی قابل تأیید نیست. این وضعیت به معنی نبود فرصت معاملاتی نیست؛ داده از Kopyon دریافت نشده است.\n"
                "علت ثبت‌شده در اجرای اخیر: HTTP 429 (محدودیت درخواست سرویس)."
            ))

    paper_counts = (
        ("paper-open", "paper_trades_opened_this_run", "معامله شبیه‌سازی‌شده جدید باز شد"),
        ("paper-close", "paper_trades_closed_this_run", "معامله شبیه‌سازی‌شده بسته شد"),
    )
    for prefix, field, description in paper_counts:
        count = int(summary.get(field) or 0)
        key = f"{prefix}:{watch.get('generated_at')}:{count}"
        if count > 0 and key not in sent_paper:
            notifications.append((key, f"🧪 Paper Trading: {count} {description}."))
            new_paper_keys.append(key)

    return notifications, state, new_event_keys, new_alert_keys, new_signal_keys, new_paper_keys, new_adoption_keys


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


def _save_state(state, path=STATE_PATH):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(path)


def _sent_state_bucket(key, event_keys, alert_keys, signal_keys, paper_keys, adoption_keys):
    if key in event_keys:
        return "sent_event_keys"
    if key in alert_keys:
        return "sent_alert_keys"
    if key in signal_keys:
        return "sent_signal_keys"
    if key in paper_keys:
        return "sent_paper_keys"
    if key in adoption_keys:
        return "sent_adoption_keys"
    if key.startswith("api-scan-error:"):
        return "sent_diagnostic_keys"
    return None


def deliver_notifications(notifications, state, event_keys, alert_keys,
                          signal_keys, paper_keys, adoption_keys,
                          token, chat_id, state_path=None, sender=None):
    """Persist each confirmed Telegram delivery before attempting the next message."""
    state_path = state_path or STATE_PATH
    sender = sender or send_message
    delivered = 0
    failed = []
    for key, message in notifications:
        try:
            sender(token, chat_id, message)
        except Exception as error:
            failed.append((key, f"{type(error).__name__}: {error}"))
            print(f"Kopyon Telegram delivery failed for {key}: {type(error).__name__}: {error}")
            continue

        bucket = _sent_state_bucket(
            key, event_keys, alert_keys, signal_keys, paper_keys, adoption_keys
        )
        if bucket:
            sent = state.setdefault(bucket, [])
            if key not in sent:
                sent.append(key)
        _save_state(state, state_path)
        delivered += 1
    return delivered, failed


def main():
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID secrets are required.")

    activity = _load(ACTIVITY_REPORT, {})
    watch = _load(WATCH_REPORT, {})
    notifications, state, event_keys, alert_keys, signal_keys, paper_keys, adoption_keys = build_notifications(activity, watch)

    delivered, failed = deliver_notifications(
        notifications, state, event_keys, alert_keys, signal_keys,
        paper_keys, adoption_keys, token, chat_id,
    )
    print(f"Kopyon Telegram notifications delivered: {delivered}")
    print(f"Kopyon Telegram notifications pending after failures: {len(failed)}")


if __name__ == "__main__":
    main()
