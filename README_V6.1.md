# AI-connect Meme Trader V6.1

Read-only Solana token intelligence upgrade for the existing V6 repository.

## Fixes and changes
- Corrected authority semantics: `mint_authority` and `freeze_authority` now consistently mean **active = true**, **revoked = false**, and **unknown = null**. This corrects the boolean inversion in the previous V6 scanner.
- RPC calls retry with exponential backoff after rate limits and transient errors. Set `SOLANA_RPC_URL` to a reliable Solana RPC endpoint to improve rate-limit resilience.
- Every PumpPortal mint is saved immediately, including tokens that do not yet have a DEX Screener pair. These display as `pending_pair` and are retried during periodic refresh.
- Holder concentration is explicitly labelled an estimate based on the largest token accounts returned by RPC. It is not a complete holder census.
- Guardian diagnostics distinguish unavailable data from verified results.
- Still read-only: no private keys, signing, swaps, buys, sells, or automatic trades.

## Files
Replace `scanner.py`, `scoring.py`, `dashboard.py`, and `api.py` in the existing Main branch with these four files. Keep your existing `start.sh`, `requirements.txt`, Render service, and environment settings unchanged.

## Optional Render environment variable
- `SOLANA_RPC_URL`: a reliable Solana mainnet RPC endpoint. Public RPC endpoints can rate-limit. If using a paid provider, add its HTTPS endpoint here.
- `SMART_MONEY_WALLETS`: optional comma-separated public wallet addresses. Watchlist matches are not proof of profitable trading.
- Existing `RUGCHECK_API_KEY`, if already configured, may remain.

Do not add a seed phrase or private key.

## Important validation
After deployment, inspect a token whose authority status is independently known. `mint_authority: false` means mint authority is revoked; `true` means active; `null` means unknown. Same meaning for freeze authority. Do not interpret a missing RPC response as safe.

The score is a transparent heuristic, not a prediction or investment recommendation. RugCheck returning no risks is not proof of safety. The scanner uses a local JSON file; Render free instances may lose local data after restarts or redeploys.
