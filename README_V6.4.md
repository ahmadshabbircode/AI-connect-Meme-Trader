# AI-connect Meme Trader V6.4

Read-only Solana token intelligence. No private keys, wallet signing, swaps, buys, sells, or automatic trading. This is an in-place code upgrade: replace only the five files in this ZIP. Keep the existing repository, Render service, `start.sh`, `requirements.txt`, Render settings, and environment variables.

## V6.4 improvements
- Best-effort Pump.fun public coin metadata lookup. Reports active bonding-curve / graduation status only when the API explicitly supplies `complete`; otherwise status remains unknown.
- Cross-checks a Pump.fun-reported pool address against the DEX Screener pair address without assuming they are identical.
- Best-effort classification of up to 10 sampled holder owner accounts using Solana RPC metadata: system-owned wallet account, executable program account, Pump.fun-program-owned account, other program-owned account, or unknown. These are account types, not human identities.
- DEX pair validation requires the queried mint to appear as the base or quote token. Liquidity is separately labelled positive-reported, zero-reported, or missing. Base/quote liquidity and pair labels are exposed when provided.
- Dashboard and API version updated to 6.4.
- Existing V6.3 protections remain: partial holder samples stay unknown, no false beneficial-owner claims, exact pair matches remain narrow, and RPC URLs are not printed in normal errors.

## Android upload steps
1. Download this ZIP and extract it on your phone.
2. Open the existing `AI-connect-Meme-Trader` GitHub repository and select the `Main` branch. Do not edit or delete `v5-backup`.
3. Upload and replace these five files in the repository root: `scanner.py`, `scoring.py`, `dashboard.py`, `api.py`, and `README_V6.4.md`.
4. Commit the changes to `Main`. Do not upload a replacement `start.sh`, `requirements.txt`, or Render configuration.
5. Wait for the existing Render service to finish deploying, then refresh the dashboard and confirm the heading says V6.4.

## Keep current Render configuration
Keep the existing `SOLANA_RPC_URL` and all current environment variables. No new API key or paid service is required by this package. The code uses the existing RPC endpoint. Owner classification adds a small number of RPC calls and is best-effort; it can remain unknown if the RPC provider limits requests.

## Important limitations
- Pump.fun metadata endpoint availability and field names can change. If unavailable, curve and graduation status remain unknown. The API's `complete` field is provider-reported and is not an independent on-chain proof.
- Program ownership does not prove an account is a bonding curve, liquidity vault, or harmless account. The scanner labels only the owning program where available; it does not automatically remove these balances from concentration estimates.
- The holder estimate still samples up to 20 largest token accounts, not every holder or beneficial owner.
- DEX-reported liquidity is not a guarantee of executable swap depth. Always review the pool, price impact, token authorities, holder distribution, and independent risk sources.
- A Pump.fun graduation report does not prove the migrated pool has meaningful liquidity.
- RugCheck returning no risks is not proof of safety. Scores are heuristics, not predictions or investment recommendations.

## Safety
No wallet connection, signing, swaps, buys, sells, or private-key handling is added. Never paste a seed phrase or private key into GitHub, Render, this scanner, or ChatGPT.
