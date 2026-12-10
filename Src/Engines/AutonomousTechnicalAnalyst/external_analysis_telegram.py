"""Telegram delivery for the independent BTC external-analysis report."""

import json
import os
from pathlib import Path

import requests


TELEGRAM_API_BASE = "https://api.telegram.org"
SOURCE_TYPE_PRIORITY = {
    "quantitative_technical_analysis": 0,
    "editorial_market_analysis": 1,
    "editorial_technical_analysis": 2,
    "technical_indicator_summary": 3,
}


def choose_representative_image(report, collection):
    """Choose one cited source screenshot that best matches the final synthesis."""
    analysis = report.get("analysis") or {}
    if report.get("status") != "success" or not analysis:
        raise ValueError("A successful BTC analysis is required for Telegram delivery.")

    decision = analysis.get("decision", "WAIT")
    bias = analysis.get("market_bias", "NEUTRAL")
    target_view = {
        "LONG": "BULLISH",
        "SHORT": "BEARISH",
        "WAIT": bias,
    }.get(decision, bias)
    cited_ids = set(analysis.get("source_references") or [])
    comparisons = {
        item.get("source_id"): item
        for item in analysis.get("analyst_comparison", [])
        if isinstance(item, dict) and item.get("source_id")
    }

    candidates = []
    for source in collection.get("sources", []):
        source_id = source.get("id")
        if source_id not in cited_ids or source.get("status") != "success":
            continue
        if source.get("kind") == "community_chart_ideas":
            continue
        image_path = source.get("screenshot_path")
        if not image_path:
            continue
        path = Path(image_path)
        if not path.is_file() or path.stat().st_size == 0:
            continue

        comparison = comparisons.get(source_id, {})
        published_view = comparison.get("published_view", "UNCLEAR")
        if published_view == target_view:
            view_priority = 0
        elif published_view == "NEUTRAL":
            view_priority = 1
        else:
            view_priority = 2
        type_priority = SOURCE_TYPE_PRIORITY.get(source.get("kind"), 5)
        freshness = str(comparison.get("freshness") or "").lower()
        freshness_priority = 0 if any(
            marker in freshness for marker in ("today", "same day", "current", "امروز")
        ) else 1
        candidates.append((
            view_priority,
            type_priority,
            freshness_priority,
            source.get("name", source_id),
            path,
            source_id,
        ))

    if not candidates:
        raise FileNotFoundError(
            "No cited, conclusion-aligned source screenshot is available; "
            "Telegram report was not sent."
        )

    candidates.sort(key=lambda item: item[:4])
    selected = candidates[0]
    return selected[4], selected[3], selected[5]


def build_telegram_caption(report, selected_source_name, report_url):
    analysis = report.get("analysis") or {}
    decision = analysis.get("decision", "WAIT")
    bias = analysis.get("market_bias", "NEUTRAL")
    confidence = analysis.get("confidence", "—")
    lines = [
        "📊 جمع‌بندی تحلیل مستقل BTC",
        f"تصمیم نهایی: {decision} | جهت غالب: {bias}",
        f"اعتبار شواهد: {confidence}/100",
        "",
        str(analysis.get("reasoning") or "جمع‌بندی در دسترس نیست."),
        "",
        f"تصویر پیوست: {selected_source_name}",
    ]
    if decision == "WAIT":
        lines.append("ورود معاملاتی تأیید نشده؛ فعلاً معامله‌ای پیشنهاد نمی‌شود.")
    else:
        lines.extend([
            f"ورود: {analysis.get('entry_price')}",
            f"حد ضرر: {analysis.get('stop_loss')}",
            "اهداف: "
            + " | ".join(str(analysis.get(field)) for field in (
                "take_profit_1", "take_profit_2", "take_profit_3"
            )),
        ])
    if analysis.get("bullish_trigger"):
        lines.append(f"شرط صعودی: {analysis['bullish_trigger']}")
    if analysis.get("bearish_trigger"):
        lines.append(f"شرط نزولی: {analysis['bearish_trigger']}")
    lines.extend([
        "",
        "این گزارش تحلیلی است؛ هیچ سفارش واقعی ثبت نشده است.",
        report_url,
    ])
    caption = "\n".join(lines)
    return caption if len(caption) <= 1024 else caption[:1021].rstrip() + "…"


def send_external_analysis_to_telegram(
    report_path,
    sources_path,
    report_url,
):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be configured "
            "as GitHub Actions secrets."
        )

    report = json.loads(Path(report_path).read_text(encoding="utf-8"))
    collection = json.loads(Path(sources_path).read_text(encoding="utf-8"))
    image_path, source_name, source_id = choose_representative_image(
        report, collection
    )
    caption = build_telegram_caption(report, source_name, report_url)
    endpoint = f"{TELEGRAM_API_BASE}/bot{token}/sendPhoto"
    mime_type = "image/jpeg" if image_path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"

    with image_path.open("rb") as image_file:
        response = requests.post(
            endpoint,
            data={"chat_id": chat_id, "caption": caption},
            files={"photo": (image_path.name, image_file, mime_type)},
            timeout=45,
        )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API rejected the BTC report: {payload}")

    message = payload.get("result", {})
    chat = message.get("chat") or {}
    return {
        "message_id": message.get("message_id"),
        "chat_type": chat.get("type"),
        "chat_title": chat.get("title"),
        "chat_username": chat.get("username"),
        "chat_matches_config": str(chat.get("id", "")) == chat_id,
        "selected_source_id": source_id,
        "selected_source_name": source_name,
        "image_path": str(image_path),
    }


def main():
    root = Path(__file__).resolve().parents[3]
    result = send_external_analysis_to_telegram(
        root / "Reports" / "BTC_External_Analysis_Report.json",
        root / "Reports" / "BTC_External_Analysis" / "sources.json",
        "https://github.com/rashidhorri23-gif/ai-crypto-trading_system/blob/main/Reports/BTC_External_Analysis_Report.md",
    )
    print(
        "Telegram API accepted BTC external analysis: "
        f"message_id={result['message_id']}, "
        f"chat_type={result.get('chat_type')}, "
        f"chat_username={result.get('chat_username')}, "
        f"chat_title={result.get('chat_title')}, "
        f"configured_chat_match={result.get('chat_matches_config')}, "
        f"image_source={result['selected_source_id']}."
    )


if __name__ == "__main__":
    main()
