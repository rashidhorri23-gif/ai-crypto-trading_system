# BTC External Technical Analysis

- Captured: 2026-12-21T17:53:45.947089+00:00
- Status: analysis_failed
- Decision: UNAVAILABLE
- Market bias: UNKNOWN
- Sources: 5 independent technical sources

Analysis unavailable: RuntimeError: Model openrouter/free: HTTP 503: {"error":{"message":"Provider returned error","code":503,"metadata":{"raw":"{\"error\":{\"message\":\"content safety screening is temporarily unavailable\"}}","provider_name":"Nvidia","is_byok":false,"previous_errors":[{"code":429,"message":"Provider returned error","provider_name":"Google AI Studio","raw":"google/gemma-4-26b-a4b-it:free is temporarily rate-limited upstream. Please retry shortly, or add your own provider key to use your own limits: https://openrouter.ai/workspaces/default/byok"},{"code":429,"message":"Provider returned error","provider_name":"Google AI Studio","raw":"google/gemma-4-31b-it:free is temporarily rate-limited upstream. Please retry shortly, or add your own provider key to use your own limits: https://openrouter.ai/workspaces/default/byok"}]}},"user_id":"user_3LNwnbfCl69WHCCbTCcE5MsZgGY"}
Model nvidia/nemotron-3.5-super-vl:free: HTTP 503: {"error":{"message":"Provider returned error","code":503,"metadata":{"raw":"{\"error\":{\"message\":\"content safety screening is temporarily unavailable\"}}","provider_name":"Nvidia","is_byok":false}},"user_id":"user_3LNwnbfCl69WHCCbTCcE5MsZgGY"}
Model google/gemma-4-26b-a4b-it:free: HTTP 429: {"error":{"message":"Provider returned error","code":429,"metadata":{"raw":"google/gemma-4-26b-a4b-it:free is temporarily rate-limited upstream. Please retry shortly, or add your own provider key to use your own limits: https://openrouter.ai/workspaces/default/byok","provider_name":"Google AI Studio","is_byok":false,"provider_error_code":"429","limit_source":"upstream_provider_shared_pool","remedy_hint":"Retry shortly, add your own provider key to use your own limits (https://openrouter.ai/workspaces/default/byok), or route to another provider with provider routing: https://openrouter.ai/docs/features/provider-routing."}},"user_id":"user_3LNwnbfCl69WHCCbTCcE5MsZgGY"}
Model google/gemma-4-31b-it:free: HTTP 429: {"error":{"message":"Provider returned error","code":429,"metadata":{"raw":"google/gemma-4-31b-it:free is temporarily rate-limited upstream. Please retry shortly, or add your own provider key to use your own limits: https://openrouter.ai/workspaces/default/byok","provider_name":"Google AI Studio","is_byok":false,"provider_error_code":"429","limit_source":"upstream_provider_shared_pool","remedy_hint":"Retry shortly, add your own provider key to use your own limits (https://openrouter.ai/workspaces/default/byok), or route to another provider with provider routing: https://openrouter.ai/docs/features/provider-routing."}},"user_id":"user_3LNwnbfCl69WHCCbTCcE5MsZgGY"}

## Source availability
- TradingView Public Ideas: success — https://www.tradingview.com/symbols/BTCUSDT/ideas/
- BTCtiming Daily Bitcoin Analysis: success — https://btctiming.com/en/analysis/BTC/
- Vexoda Bitcoin Technical Analysis: success — https://vexoda.com/en/analysis/btcusd
- Delta Exchange Daily Crypto Research: success — https://www.delta.exchange/blog/daily-crypto-price-analysis
- CoinLore Bitcoin Technical Analysis: success — https://www.coinlore.com/coin/bitcoin/technical-analysis
- Investember BTC/USD Technical Analysis: error — https://investember.com/technical-analysis/btc-usd
  - TimeoutError: Page.goto: Timeout 45000ms exceeded.
Call log:
  - navigating to "https://investember.com/technical-analysis/btc-usd", waiting until "domcontentloaded"

- Finora Bitcoin Technical Analysis: success — https://finorabot.com/analysis/btc/
