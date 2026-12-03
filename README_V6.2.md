# AI-connect Meme Trader V6.2

Read-only Solana token intelligence. No private keys, wallet signing, swaps, buys, sells, or automatic trading.

## V6.2 reliability changes
- Splits `getMultipleAccounts` holder lookups into small batches (default 5 accounts).
- Automatically splits a batch further if the RPC returns HTTP 413.
- Limits concurrent RPC requests and spaces requests to reduce free-tier throttling.
- Retries transient RPC failures with exponential backoff and jitter.
- Caches holder results briefly to reduce duplicate RPC traffic.
- Does not print the credential-bearing RPC URL in startup logs or HTTP error messages.
- Keeps unavailable holder information as Unknown rather than treating it as safe.

## Render configuration
Keep the existing `SOLANA_RPC_URL` environment variable and its current QuickNode HTTPS endpoint. Do not put the endpoint in GitHub or public logs. No new API key or paid plan is required for this code change.

Optional tuning variables (defaults are conservative):
- `HOLDER_RPC_BATCH_SIZE=5` (allowed 1–10)
- `RPC_MAX_CONCURRENT=2` (allowed 1–4)
- `RPC_MIN_INTERVAL_MS=250`
- `HOLDER_CACHE_TTL_SECONDS=900`

Do not change `start.sh`, `requirements.txt`, or existing Render start/build commands for this upgrade.

## Notes and limitations
- Top-10 concentration is an estimate from the largest token accounts returned by Solana RPC, not a complete holder census.
- If the RPC provider still rejects requests or data is missing, holder concentration remains Unknown.
- Wallet watchlist overlap only indicates a configured public address appears among identified largest owners; it does not establish profitability or trading skill.
- RugCheck returning no risks is not proof of safety.
- This software is informational only and does not execute trades.
