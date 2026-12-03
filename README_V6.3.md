# AI-connect Meme Trader V6.3

Read-only Solana token intelligence. No private keys, wallet signing, swaps, buys, sells, or automatic trading.

## V6.3 changes
- Replaces `getMultipleAccounts` holder batches with individual `getAccountInfo` requests to avoid oversized batch responses (HTTP 413).
- Holder estimates are marked unavailable if any of the sampled largest accounts cannot be fetched; partial samples are not presented as complete concentration.
- Aggregates the sampled token accounts by parsed token-account owner.
- Separately reports raw top-10 identified-owner concentration and a limited estimate excluding only exact matches to the DEX pair address.
- Labels exact pair-address matches as direct associations only; this does not identify every pool vault, bonding curve, PDA, team wallet, insider, or beneficial owner.
- Adds explicit zero-liquidity warnings and validates DEX pair creation timestamps for future/invalid values.
- Updates dashboard and API version to 6.3.

## Render settings
Keep existing `SOLANA_RPC_URL` and current QuickNode HTTPS endpoint. No new key or provider is required for this code change. Existing RPC pacing variables remain supported:
- `RPC_MAX_CONCURRENT` (default 2)
- `RPC_MIN_INTERVAL_MS` (default 250)
- `HOLDER_CACHE_TTL_SECONDS` (default 900)

Do not change `start.sh`, `requirements.txt`, Render start/build commands, or existing environment variables for this upgrade.

## Important limitations
- This does not comprehensively identify liquidity-pool vaults, bonding curves, program-derived addresses, team/insider wallets, or beneficial owners.
- Excluding an exact DEX pair address is a narrow heuristic, not a complete adjusted-holder calculation. The dashboard explicitly labels the estimate.
- Holder concentration is based on up to 20 largest token accounts and is not a complete census. If any account fetch fails, it stays Unknown.
- A DEX verified pair does not prove usable liquidity. Zero USD liquidity is flagged.
- Timestamp checks only flag future/invalid DEX pair timestamps; they do not independently prove token launch time.
- RugCheck returning no risks is not proof of safety.
- Scores are transparent heuristics, not predictions or investment recommendations.
