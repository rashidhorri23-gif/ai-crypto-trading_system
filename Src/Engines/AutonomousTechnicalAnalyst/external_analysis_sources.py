"""Collect public BTC technical-analysis material from independent websites."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import sync_playwright


SOURCES = [
    {
        "id": "tradingview_ideas",
        "name": "TradingView Public Ideas",
        "url": "https://www.tradingview.com/symbols/BTCUSDT/ideas/",
        "kind": "community_chart_ideas",
    },
    {
        "id": "btctiming_daily_analysis",
        "name": "BTCtiming Daily Bitcoin Analysis",
        "url": "https://btctiming.com/en/analysis/BTC/",
        "kind": "quantitative_technical_analysis",
    },
    {
        "id": "vexoda_bitcoin_analysis",
        "name": "Vexoda Bitcoin Technical Analysis",
        "url": "https://vexoda.com/en/analysis/btcusd",
        "kind": "quantitative_technical_analysis",
    },
    {
        "id": "delta_exchange_research",
        "name": "Delta Exchange Daily Crypto Research",
        "url": "https://www.delta.exchange/blog/daily-crypto-price-analysis",
        "kind": "editorial_market_analysis",
    },
    {
        "id": "coinlore_btc_technical",
        "name": "CoinLore Bitcoin Technical Analysis",
        "url": "https://www.coinlore.com/coin/bitcoin/technical-analysis",
        "kind": "quantitative_technical_analysis",
    },
    {
        "id": "investember_btc_technical",
        "name": "Investember BTC/USD Technical Analysis",
        "url": "https://investember.com/technical-analysis/btc-usd",
        "kind": "quantitative_technical_analysis",
    },
    {
        "id": "finora_btc_analysis",
        "name": "Finora Bitcoin Technical Analysis",
        "url": "https://finorabot.com/analysis/btc/",
        "kind": "quantitative_technical_analysis",
    },
]

MAX_TEXT_CHARS = 10000
MAX_IDEAS_PER_SOURCE = 12


def _clean_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _extract_ideas(page, base_url, source_id):
    ideas = []
    try:
        anchors = page.locator("a[href]").evaluate_all(
            """nodes => nodes.map(node => {
                const href = node.href || "";
                const text = (node.innerText || node.textContent || "").trim();
                const card = node.closest("article") ||
                    node.parentElement?.parentElement ||
                    node.parentElement;
                return {
                    href,
                    text,
                    cardText: (card?.innerText || "").trim()
                };
            })"""
        )
    except Exception:
        return ideas

    seen = set()
    for item in anchors:
        href = item.get("href", "")
        label = _clean_text(item.get("text"))
        card_text = _clean_text(item.get("cardText"))
        if source_id == "tradingview_ideas":
            relevant = "/chart/" in href and ("BTC" in href.upper() or "BITCOIN" in card_text.upper())
        else:
            relevant = (
                "bitcoin" in href.lower()
                and len(card_text) >= 100
                and any(term in card_text.lower() for term in ("technical", "analysis", "btc", "bitcoin"))
            )
        if not relevant or href in seen:
            continue
        seen.add(href)
        text = card_text or label
        if len(text) < 35:
            continue
        ideas.append({
            "title": label[:240] or "Untitled public analysis",
            "url": urljoin(base_url, href),
            "text": text[:1800],
        })
        if len(ideas) >= MAX_IDEAS_PER_SOURCE:
            break
    return ideas


def collect_public_sources(output_dir):
    """Capture source pages, visible text, links and timestamps.

    A source failure is recorded and never replaced with fabricated evidence.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    captured_at = datetime.now(timezone.utc).isoformat()
    results = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1440, "height": 1100},
            device_scale_factor=1,
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
        )

        for source in SOURCES:
            page = None
            result = {
                **source,
                "status": "error",
                "captured_at_utc": captured_at,
                "published_at_utc": None,
                "page_title": None,
                "page_text": "",
                "ideas": [],
                "screenshot_path": None,
                "error": None,
            }
            try:
                page = context.new_page()
                response = None
                for attempt in range(3):
                    response = page.goto(
                        source["url"],
                        wait_until="domcontentloaded",
                        timeout=45000,
                    )
                    status = response.status if response else None
                    if status not in {429, 500, 502, 503, 504} or attempt == 2:
                        break
                    delay_ms = 2000 * (attempt + 1)
                    print(
                        f"WARNING: {source['id']} returned HTTP {status}; "
                        f"retrying after {delay_ms // 1000} seconds."
                    )
                    page.wait_for_timeout(delay_ms)

                page.wait_for_timeout(4500)
                result["http_status"] = response.status if response else None
                if response and response.status >= 400:
                    raise RuntimeError(f"Source returned HTTP {response.status}.")
                result["page_title"] = page.title()
                result["page_text"] = _clean_text(
                    page.locator("body").inner_text(timeout=12000)
                )[:MAX_TEXT_CHARS]
                result["ideas"] = _extract_ideas(
                    page, source["url"], source["id"]
                )
                published_meta = page.locator(
                    'meta[property="article:published_time"]'
                )
                if published_meta.count():
                    result["published_at_utc"] = published_meta.first.get_attribute(
                        "content", timeout=1500
                    )
                screenshot = output_dir / f'{source["id"]}.png'
                page.screenshot(
                    path=str(screenshot),
                    full_page=False,
                    animations="disabled",
                )
                result["screenshot_path"] = str(screenshot)
                result["screenshot_paths"] = [str(screenshot)]

                detail_limit = 3 if source["id"] in {
                    "tradingview_ideas", "coindesk_bitcoin_analysis"
                } else (2 if source["id"] == "fxstreet_analysis" else 0)
                for idea_index, idea in enumerate(result["ideas"][:detail_limit], start=1):
                    detail_page = None
                    try:
                        detail_page = context.new_page()
                        detail_response = detail_page.goto(
                            idea["url"],
                            wait_until="domcontentloaded",
                            timeout=35000,
                        )
                        detail_page.wait_for_timeout(3000)
                        if detail_response and detail_response.status < 400:
                            idea["detail_text"] = _clean_text(
                                detail_page.locator("body").inner_text(timeout=10000)
                            )[:3000]
                            detail_meta = detail_page.locator(
                                'meta[property="article:published_time"]'
                            )
                            if detail_meta.count():
                                idea["published_at_utc"] = detail_meta.first.get_attribute(
                                    "content", timeout=1500
                                )
                            detail_image = output_dir / (
                                f'{source["id"]}_idea_{idea_index}.png'
                            )
                            detail_page.screenshot(
                                path=str(detail_image),
                                full_page=False,
                                animations="disabled",
                            )
                            idea["screenshot_path"] = str(detail_image)
                            result["screenshot_paths"].append(str(detail_image))
                        else:
                            idea["detail_error"] = (
                                f"HTTP {detail_response.status}"
                                if detail_response else "No HTTP response"
                            )
                    except Exception as detail_error:
                        idea["detail_error"] = (
                            f"{type(detail_error).__name__}: {detail_error}"
                        )
                    finally:
                        if detail_page is not None:
                            detail_page.close()

                blocked_markers = (
                    "access denied",
                    "just a moment...",
                    "verify you are human",
                    "checking your browser",
                )
                if any(marker in result["page_text"].lower() for marker in blocked_markers):
                    result["error"] = "Source returned an anti-bot or access-denied page."
                elif result["page_text"]:
                    result["status"] = "success"
                else:
                    result["error"] = "Page loaded but no readable text was found."
            except Exception as error:
                result["error"] = f"{type(error).__name__}: {error}"
            finally:
                results.append(result)
                if page is not None:
                    page.close()

        context.close()
        browser.close()

    return {
        "captured_at_utc": captured_at,
        "sources": results,
        "successful_source_count": sum(
            item["status"] == "success" for item in results
        ),
    }


def save_source_collection(collection, output_path):
    Path(output_path).write_text(
        json.dumps(collection, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def main():
    root = Path(__file__).resolve().parents[3]
    report_dir = root / "Reports" / "BTC_External_Analysis"
    collection = collect_public_sources(report_dir)
    output = report_dir / "sources.json"
    save_source_collection(collection, output)
    print(
        f"Collected {collection['successful_source_count']} of "
        f"{len(collection['sources'])} public BTC analysis sources."
    )
    for source in collection["sources"]:
        print(
            f"{source['id']}: {source['status']} "
            f"(ideas={len(source['ideas'])})"
        )
        if source["error"]:
            print("  " + source["error"])
    print(f"Source collection saved: {output}")


if __name__ == "__main__":
    main()
