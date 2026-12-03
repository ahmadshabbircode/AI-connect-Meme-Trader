# AI-connect Meme Trader V6

V6 extends the existing V5 repository in-place. It remains read-only: no private keys, wallet signing, swaps, automatic trades or buy/sell instructions.

## Included
- PumpPortal new-token listener with reconnect/backoff.
- DEX Screener enrichment.
- Solana RPC mint/freeze authority checks.
- Top-10 holder-owner concentration estimate using `getTokenLargestAccounts`, `getMultipleAccounts` and `getTokenSupply`.
- Optional configured wallet watchlist overlap (`SMART_MONEY_WALLETS`).
- RugCheck summary and surfaced critical/danger risks when the API returns them.
- AI Guardian-style heartbeat, connection state, last error and deterministic diagnostic messages.
- Transparent heuristic score and Streamlit dashboard.

## Important limitations
- Watchlist overlap is NOT proof that a wallet is profitable or skilled. The app does not calculate historical wallet PnL.
- Holder concentration can be incomplete if RPC responses are limited, token accounts are not parsed, or the provider rate-limits requests. Unknown remains unknown.
- RugCheck availability and response fields may change. Missing results are not a safety pass.
- No Pump.fun bonding curve graduation percentage, Bubblemaps graph clustering, social trend APIs, or LLM-generated analysis is included in this build.
- Heuristic score is not a prediction or investment recommendation. A low risk flag is not proof of safety.

## Deploy
1. Back up the working V5 repository or create a branch named `v6-test`.
2. Replace `scanner.py`, `scoring.py`, `dashboard.py`, and `api.py` with the files in this package.
3. Keep your existing `start.sh` and `requirements.txt` (the existing requirements already cover these files).
4. Commit the changes and wait for Render deployment.
5. In Render environment variables, optionally set:
   - `SOLANA_RPC_URL` to a reliable Solana RPC endpoint.
   - `RUGCHECK_API_KEY` if your RugCheck access requires it.
   - `SMART_MONEY_WALLETS` to comma-separated public wallet addresses you independently trust.
   - `SCANNER_WORKERS` (default 5).
   - `SCAN_INTERVAL_SECONDS` (default 180).
6. Do not add private keys or seed phrases.

## Storage note
This package keeps the current single-service local JSON storage model. If the dashboard and scanner are split into separate Render services, they will NOT share local files. Use shared PostgreSQL or another shared store before splitting services.
