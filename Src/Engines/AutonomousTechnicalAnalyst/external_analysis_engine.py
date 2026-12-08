"""AI synthesis of independent public BTC technical-analysis sources."""

import json
import math
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw

from .external_analysis_sources import collect_public_sources, save_source_collection
from .vision_provider import ask_openrouter_vision


MINIMUM_SUCCESSFUL_SOURCES = 2
IMAGE_WIDTH = 1100
IMAGE_HEIGHT = 760


def build_evidence_board(collection, output_path):
    cards = []
    for source in collection["sources"]:
        if source["status"] != "success":
            continue
        # Use one source-page screenshot per publisher. Individual community
        # chart screenshots can contain stale historical prices and overwhelm
        # the vision model when several ideas are attached.
        image_path = source.get("screenshot_path")
        if not image_path:
            continue
        path = Path(image_path)
        if not path.is_file():
            continue
        with Image.open(path) as image:
            image = image.convert("RGB")
            image.thumbnail((IMAGE_WIDTH - 40, IMAGE_HEIGHT - 90))
            card = Image.new("RGB", (IMAGE_WIDTH, IMAGE_HEIGHT), "white")
            draw = ImageDraw.Draw(card)
            draw.text((20, 18), source["name"], fill="black")
            card.paste(image, (20, 55))
            cards.append(card)

    if not cards:
        raise ValueError("No source screenshots are available for AI review.")

    board = Image.new(
        "RGB",
        (IMAGE_WIDTH, IMAGE_HEIGHT * len(cards)),
        "#e8edf2",
    )
    for index, card in enumerate(cards):
        board.paste(card, (0, index * IMAGE_HEIGHT))

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    board.save(output_path, format="JPEG", quality=78, optimize=True)
    return output_path


def build_analysis_prompt(collection):
    successful = [
        source for source in collection["sources"]
        if source["status"] == "success"
    ]
    evidence = []
    for source in successful:
        evidence.append({
            "source_id": source["id"],
            "source_name": source["name"],
            "source_type": source["kind"],
            "url": source["url"],
            "page_title": source["page_title"],
            "published_at_utc": source["published_at_utc"],
            "captured_at_utc": source["captured_at_utc"],
            "page_text": source["page_text"][:1800],
            "public_ideas": [
                {
                    "title": idea.get("title"),
                    "url": idea.get("url"),
                    "text": (idea.get("text") or "")[:600],
                    "detail_text": (idea.get("detail_text") or "")[:1000],
                    "published_at_utc": idea.get("published_at_utc"),
                }
                for idea in source["ideas"][:2]
            ],
        })

    evidence_json = json.dumps(
        evidence,
        ensure_ascii=False,
        separators=(",", ":"),
    )

    return f"""
You are an independent senior BTC technical analyst reviewing evidence
published by multiple external analysts and technical-analysis websites.

This is a source-comparison task, not a request to invent a chart analysis.
Review the attached source-page screenshots AND the extracted source evidence below.
Use the page screenshots for current context; community idea text may describe
older market conditions.

SOURCE EVIDENCE:
{evidence_json}

MANDATORY RULES:
- Analyze BTC only.
- Separate analyst-published opinions from your own synthesis.
- Attribute every reported view to its source_id.
- Do not treat Investing.com indicator summaries as human analyst forecasts.
- Treat TradingView public ideas as individual community opinions, not verified
  professional calls. Do not count several ideas from one author as independent.
- FXStreet editorial analysis must retain its publication time when available.
- Ignore comments, advertisements, unrelated news, and stale material.
- Treat the capture timestamp as the time the page was collected, NOT its publication time.
- Never treat an old community post as a current market view. A specific idea is
  eligible for current levels only when its publication/update time is within
  the last 48 hours and its quoted BTC price is consistent with the live quote
  on the source page. If time is missing or its quoted price differs from the
  live quote by more than 3%, mark it stale/uncertain and do not use its levels
  for entry, stop, targets, or current support/resistance.
- Older posts may be mentioned only as historical context, clearly labelled.
- Prefer current quantitative source pages with visible capture-date context.
- Keep the final JSON concise: compare at most four independent sources, use
  no more than three key levels per source, and keep each explanation brief.
- Never invent a chart pattern, price level, entry, stop, target, timeframe,
  publication time, author, or source.
- If a value cannot be read from the source, return null and explain why.
- Identify conflicting views explicitly. Do not manufacture consensus.
- Give more weight to specific, recent, technically explained chart analysis
  than to generic bullish/bearish statements.
- Do not convert an indicator summary directly into a trade.
- If fewer than two independent usable source views remain, decision must be WAIT.
- A trade setup is optional. WAIT is preferable to a weak or unsupported trade.
- All price values must refer to BTC/USD or BTC/USDT and be internally coherent.
- This is analysis only. Do not imply that an order was placed.

Return exactly one valid JSON object with this schema:
{{
  "decision": "LONG | SHORT | WAIT",
  "market_bias": "BULLISH | BEARISH | NEUTRAL",
  "confidence": 0,
  "reasoning": "Persian explanation",
  "source_consensus": "Persian summary of agreement and disagreement",
  "analyst_comparison": [
    {{
      "source_id": "one supplied source id",
      "published_view": "BULLISH | BEARISH | NEUTRAL | UNCLEAR",
      "key_levels": ["only source-supported levels"],
      "summary": "Persian concise summary",
      "freshness": "publication time or UNKNOWN"
    }}
  ],
  "bullish_scenario": {{
    "trigger": "Persian condition",
    "supporting_evidence": ["source-supported evidence"],
    "target_zone": [null, null],
    "invalidation": null
  }},
  "bearish_scenario": {{
    "trigger": "Persian condition",
    "supporting_evidence": ["source-supported evidence"],
    "target_zone": [null, null],
    "invalidation": null
  }},
  "entry_price": null,
  "stop_loss": null,
  "take_profit_1": null,
  "take_profit_2": null,
  "take_profit_3": null,
  "risk_reward_ratio": null,
  "source_references": ["source ids used"],
  "data_limitations": ["Persian limitations"]
}}

For WAIT, all entry, stop, take-profit and risk_reward_ratio fields must be null.
For LONG, stop_loss must be below entry_price and targets must be above it in
ascending order. For SHORT, stop_loss must be above entry_price and targets
must be below it in descending order. If a defensible setup cannot be derived,
choose WAIT.

Confidence is evidence quality, not a statistically calibrated win probability.
Use Persian for all explanatory text. Return JSON only.
""".strip()


def validate_analysis(data, available_source_ids):
    required = {
        "decision", "market_bias", "confidence", "reasoning",
        "source_consensus", "analyst_comparison", "bullish_scenario",
        "bearish_scenario", "entry_price", "stop_loss", "take_profit_1",
        "take_profit_2", "take_profit_3", "risk_reward_ratio",
        "source_references", "data_limitations",
    }
    missing = required.difference(data)
    if missing:
        raise ValueError(f"AI analysis is missing fields: {sorted(missing)}")

    if data["decision"] not in {"LONG", "SHORT", "WAIT"}:
        raise ValueError("AI decision must be LONG, SHORT or WAIT.")
    if data["market_bias"] not in {"BULLISH", "BEARISH", "NEUTRAL"}:
        raise ValueError("AI market_bias is invalid.")
    confidence = data["confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValueError("AI confidence must be numeric.")
    if not 0 <= confidence <= 100:
        raise ValueError("AI confidence must be between 0 and 100.")

    references = data["source_references"]
    if not isinstance(references, list) or len(set(references)) < 2:
        raise ValueError("AI must cite at least two independent collected sources.")
    if not set(references).issubset(available_source_ids):
        raise ValueError("AI cited a source that was not collected.")

    numeric_fields = (
        "entry_price", "stop_loss", "take_profit_1",
        "take_profit_2", "take_profit_3", "risk_reward_ratio",
    )
    for field in numeric_fields:
        value = data[field]
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
        ):
            raise ValueError(f"AI field {field} must be numeric or null.")

    if data["decision"] == "WAIT":
        if any(data[field] is not None for field in numeric_fields):
            raise ValueError("WAIT analysis must not contain trade levels.")
    else:
        values = [data[field] for field in numeric_fields[:5]]
        if any(value is None or value <= 0 for value in values):
            raise ValueError("LONG/SHORT analysis requires positive trade levels.")
        entry, stop, tp1, tp2, tp3 = values
        if data["decision"] == "LONG":
            valid = stop < entry < tp1 < tp2 < tp3
        else:
            valid = stop > entry > tp1 > tp2 > tp3
        if not valid:
            raise ValueError("Trade levels have invalid LONG/SHORT geometry.")
        expected_bias = "BULLISH" if data["decision"] == "LONG" else "BEARISH"
        if data["market_bias"] != expected_bias:
            raise ValueError("Trade decision conflicts with market_bias.")
        reward_ratio = data["risk_reward_ratio"]
        if reward_ratio is None or reward_ratio <= 0:
            raise ValueError("Trade setup requires a positive risk/reward ratio.")
        expected_ratio = abs(tp1 - entry) / abs(entry - stop)
        if abs(reward_ratio - expected_ratio) > max(0.1, expected_ratio * 0.2):
            raise ValueError("Risk/reward ratio does not match entry, stop and TP1.")

    if not isinstance(data["analyst_comparison"], list):
        raise ValueError("analyst_comparison must be a list.")
    compared_sources = {
        item.get("source_id")
        for item in data["analyst_comparison"]
        if isinstance(item, dict)
    }
    if len(compared_sources) < 2:
        raise ValueError("Analyst comparison must include at least two sources.")
    if not compared_sources.issubset(available_source_ids):
        raise ValueError("Analyst comparison contains an unknown source.")
    for item in data["analyst_comparison"]:
        if item.get("source_id") not in available_source_ids:
            raise ValueError("Analyst comparison contains an unknown source.")


def render_markdown(report):
    analysis = report.get("analysis")
    if not isinstance(analysis, dict):
        analysis = {}
    lines = [
        "# BTC External Technical Analysis",
        "",
        f"- Captured: {report.get('captured_at_utc', 'UNKNOWN')}",
        f"- Status: {report.get('status', 'UNKNOWN')}",
        f"- Decision: {analysis.get('decision', 'UNAVAILABLE')}",
        f"- Market bias: {analysis.get('market_bias', 'UNKNOWN')}",
        "",
    ]
    if analysis:
        lines.extend([
            "## Synthesis",
            analysis.get("reasoning", ""),
            "",
            "## Source consensus",
            analysis.get("source_consensus", ""),
            "",
            "## Analyst comparison",
        ])
        for item in analysis.get("analyst_comparison", []):
            lines.append(
                f"- **{item.get('source_id')}** — "
                f"{item.get('published_view')}: {item.get('summary')}"
            )
        lines.extend([
            "",
            "## Scenarios",
            f"- Bullish trigger: {(analysis.get('bullish_scenario') or {}).get('trigger', 'UNAVAILABLE')}",
            f"- Bearish trigger: {(analysis.get('bearish_scenario') or {}).get('trigger', 'UNAVAILABLE')}",
            "",
            "## Trade levels",
            f"- Entry: {analysis.get('entry_price')}",
            f"- Stop: {analysis.get('stop_loss')}",
            f"- Targets: {analysis.get('take_profit_1')}, "
            f"{analysis.get('take_profit_2')}, {analysis.get('take_profit_3')}",
            "",
            "## Limitations",
        ])
        lines.extend(f"- {item}" for item in analysis.get("data_limitations", []))
    else:
        lines.append(f"Analysis unavailable: {report.get('error', 'Unknown error')}")
    lines.extend(["", "## Source availability"])
    for source in report.get("sources", []):
        lines.append(
            f"- {source['name']}: {source['status']} — {source['url']}"
        )
        if source.get("error"):
            lines.append(f"  - {source['error']}")
    return "\n".join(lines) + "\n"


def run_external_btc_analysis():
    root = Path(__file__).resolve().parents[3]
    report_dir = root / "Reports" / "BTC_External_Analysis"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_json = root / "Reports" / "BTC_External_Analysis_Report.json"
    report_markdown = root / "Reports" / "BTC_External_Analysis_Report.md"
    signal_dir = root / "Data" / "Signals"
    signal_dir.mkdir(parents=True, exist_ok=True)

    collection = collect_public_sources(report_dir)
    save_source_collection(collection, report_dir / "sources.json")

    report = {
        "schema_version": "1.0",
        "captured_at_utc": collection["captured_at_utc"],
        "status": "insufficient_sources",
        "asset": "BTC",
        "analysis_interval_hours": 4,
        "successful_source_count": collection["successful_source_count"],
        "sources": [
            {
                key: source.get(key)
                for key in (
                    "id", "name", "url", "kind", "status",
                    "captured_at_utc", "published_at_utc",
                    "page_title", "http_status", "error",
                )
            } | {
                "ideas": [
                    {
                        field: idea.get(field)
                        for field in (
                            "title", "url", "text", "detail_text",
                            "published_at_utc",
                        )
                    }
                    for idea in source["ideas"]
                ]
            }
            for source in collection["sources"]
        ],
        "analysis": None,
        "error": None,
    }

    if collection["successful_source_count"] < MINIMUM_SUCCESSFUL_SOURCES:
        report["error"] = (
            "Fewer than two public sources were collected successfully; "
            "AI synthesis was skipped."
        )
    else:
        try:
            board = build_evidence_board(
                collection,
                report_dir / "source_evidence_board.jpg",
            )
            source_ids = {
                source["id"] for source in collection["sources"]
                if source["status"] == "success"
            }
            prompt = build_analysis_prompt(collection)
            result = ask_openrouter_vision(
                board,
                prompt,
                response_validator=lambda data: validate_analysis(
                    data, source_ids
                ),
            )
            if result["status"] != "success":
                raise RuntimeError(result["error"] or "Vision analysis failed.")
            analysis = json.loads(result["content"])
            report["analysis"] = analysis
            report["model"] = result["model"]
            report["status"] = "success"
        except Exception as error:
            report["error"] = f"{type(error).__name__}: {error}"
            report["status"] = "analysis_failed"

    report_json.write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False),
        encoding="utf-8",
    )
    report_markdown.write_text(
        render_markdown(report),
        encoding="utf-8",
    )
    latest_path = signal_dir / "btc_external_analysis_latest.json"
    latest_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False),
        encoding="utf-8",
    )
    print(
        f"BTC external analysis status={report['status']}; "
        f"sources={report['successful_source_count']}/"
        f"{len(report['sources'])}."
    )
    if report["error"]:
        print("Analysis note: " + report["error"])
    return report


def main():
    report = run_external_btc_analysis()
    if report["status"] != "success":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
