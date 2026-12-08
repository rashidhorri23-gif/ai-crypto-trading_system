# BTC External Technical Analysis

## Purpose

Replace the scheduled legacy BTC chart-analysis loop with a four-hour evidence review of public third-party technical-analysis sources.

## Sources

- TradingView public BTCUSDT Ideas: community chart ideas and their linked chart pages.
- Investing.com Bitcoin Technical Analysis: indicator and moving-average summaries.
- FXStreet Bitcoin analysis: editorial technical analysis and linked articles.

The collector stores each source URL, capture time, publication time when exposed, visible text, chart screenshots, and per-source failures. A blocked or inaccessible page is marked unavailable; it is not replaced with invented evidence.

## AI synthesis

The engine builds a visual evidence board from captured pages and individual public analysis pages, then sends it with extracted source text to the existing OpenRouter vision provider.

The model must:
- compare published analyst views separately from its own synthesis;
- identify agreement and disagreement;
- cite at least two collected source platforms;
- distinguish indicator summaries from human analyst forecasts;
- avoid stale or unsupported levels and chart patterns;
- return WAIT if evidence is insufficient.

Python validates source references, confidence range, decision values, trade-level geometry, and the risk/reward ratio.

## Schedule and outputs

GitHub Actions runs at minute 17 every four hours (UTC).

Outputs:
- `Reports/BTC_External_Analysis_Report.json`
- `Reports/BTC_External_Analysis_Report.md`
- `Reports/BTC_External_Analysis/` (source captures and evidence board)
- `Data/Signals/btc_external_analysis_latest.json`

This report is deliberately separate from `current_btc_signal.json` and is not connected to the legacy scenario monitor, signal monitor, Paper Trading, or exchange execution.

## Rollout

The old BTC scheduled analysis and monitor workflows are disabled but remain manually dispatchable for rollback and reference. The legacy code is retained. The new pipeline must be validated against actual scheduled-run artifacts before any future integration with Paper Trading is considered.

## Telegram delivery

Scheduled runs and manual runs on the main branch send the report to the configured Telegram channel using `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` repository secrets.

The attached image is selected from a cited source screenshot. Selection prioritizes a source whose published view matches the final market bias, then prefers quantitative analysis sources. Undated community chart ideas are excluded. If no suitable cited screenshot exists, delivery stops rather than sending an unrelated image.

The Telegram caption includes the final decision, market bias, evidence-quality score, concise synthesis, relevant scenario triggers, and report link. A WAIT decision is explicitly presented as no active trade. This delivery does not connect to Paper Trading or exchange execution.
