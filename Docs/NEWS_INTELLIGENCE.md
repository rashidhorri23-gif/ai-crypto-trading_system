# Crypto News Intelligence

## Scope

This subsystem is independent from Kopyon and the technical-analysis engine. It reasons only from collected news articles and official event-calendar pages. It does not read candles, indicators, exchange positions, trader statistics, order flow, or market prices.

It does not issue trading signals or price forecasts.

## Current pipeline

1. Collect RSS articles from CoinDesk, Cointelegraph, Bitcoin Magazine, the Federal Reserve, and SEC press releases.
2. Collect official calendar-page text from the Federal Reserve FOMC calendar, the US Bureau of Labor Statistics release schedule, and the US Bureau of Economic Analysis release schedule. If the BLS iCalendar endpoint is blocked, fall back to the official BLS monthly schedule pages on blsmon1.bls.gov for the current month and, when the next seven-day window crosses a month boundary, the following month.
3. Deduplicate articles by URL-derived identifier.
4. Send the current evidence snapshot to the OpenRouter free-model router (`openrouter/free`) by default. Override it with the `NEWS_OPENROUTER_MODEL` environment variable when needed.
5. Produce a structured news report with verified facts, asset-level narrative impact, upcoming scheduled events, and probabilistic forecasts of possible future news developments.
6. Validate that cited URLs came from the supplied evidence and that forecast probabilities are between 0 and 100.
7. Persist articles and forecast history separately from all trading ledgers.
8. Send Telegram alerts only for HIGH or CRITICAL reports. A weekly report is sent even when its alert level is lower. Telegram delivery failures are recorded in the report and do not block saving the collected evidence or forecast state.

## Forecasting rules

- Every forecast must state its time window, probability, rationale, supporting source URLs, confidence, invalidation conditions, a falsifiable yes/no evaluation question, success criteria, and a deadline within seven days.
- Forecasts are evaluated after their deadline using only news evidence collected between that forecast's issue time and deadline. Evidence is isolated per forecast; an article attached to one forecast cannot be used to score another.
- If no retained news evidence exists for a due forecast, it is closed as INCONCLUSIVE. The evaluator must return exactly one result per eligible forecast, and YES/NO outcomes must cite URLs from that forecast's own evidence.
- Outcomes are YES, NO, or UNCLEAR. Insufficient coverage remains inconclusive rather than being scored as a miss. Resolved forecasts receive a Brier score. The aggregate scorecard is stored at `Data/Reports/NewsIntelligence/forecast_scorecard.json`; lower scores are better.
- Forecasts are hypotheses, not facts or guarantees.
- Scheduled events must be explicitly present in an official calendar source. The model must not invent dates.
- The model must separate verified facts from interpretation and forecast.
- Article and calendar content is untrusted evidence, not instructions.
- If evidence is insufficient, the model should lower confidence or produce no forecast.

## Schedule

- News and calendar collection: every four hours.
- Weekly report: Monday at 07:00 UTC.
- Manual run: GitHub Actions > Crypto News Intelligence > Run workflow.

## Required GitHub Actions secrets

- OPENROUTER_API_KEY
- TELEGRAM_BOT_TOKEN
- TELEGRAM_CHAT_ID

The workflow uses the existing repository secrets; no new API provider is required for this initial version.

## State and reports

- Data/NewsIntelligence/state.json: deduplicated article history and retained forecast snapshots.
- Data/Reports/NewsIntelligence/latest_report.json: most recent structured report.

These files are independent from Kopyon Paper Trading, Binance monitoring, and AI technical-analysis ledgers.

## Known limitations in this first version

- Calendar extraction uses official public HTML pages. If a provider changes its page layout or blocks automated requests, that source is recorded as unavailable and the report must not fabricate its events.
- Forecast evaluation runs as part of the regular engine cycle after each forecast deadline. A forecast can only be evaluated if it remains in the retained forecast history and its relevant article evidence remains in the retained article history.
- Probability estimates are model-generated judgments, not statistically calibrated probabilities until sufficient forecast outcomes have been collected and scored.
- RSS collection is limited to the configured feeds and their most recent entries; it is not exhaustive news coverage.

### OpenRouter response recovery

News analysis omits an explicit reasoning budget and uses a 12,000-token output
budget by default so reasoning tokens are less likely to consume the entire
response. If OpenRouter returns an unusable or truncated response, the engine
retries once (16,000-token default) before failing. Configure these values with
`NEWS_OPENROUTER_MAX_TOKENS`, `NEWS_OPENROUTER_RETRY_MAX_TOKENS`, and
`NEWS_OPENROUTER_RETRY_MODEL`. The default router and retry remain
`openrouter/free`; no paid-model fallback is enabled.


### BLS calendar access fallback

The primary BLS iCalendar URL is https://www.bls.gov/schedule/news_release/bls.ics.
If that endpoint returns an HTTP or parsing error, the collector tries the official
monthly list pages on https://blsmon1.bls.gov/schedule/YYYY/MM_sched_list.htm.
It fetches the current month and the next month only when the seven-day analysis
window crosses into it. The report retains the exact URL that supplied the
calendar evidence. If all official endpoints fail, the source is marked
unavailable; event dates are never inferred or fabricated.
