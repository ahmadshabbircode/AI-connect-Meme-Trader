"""AI-connect Meme Trader V6.2 - read-only Solana token intelligence."""
import os, time, json, asyncio, logging, threading, random
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

import requests
import websockets
from dotenv import load_dotenv
from scoring import score_token

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB = os.getenv("TOKEN_DB_PATH", os.path.join(DATA_DIR, "tokens.json"))
STATUS_FILE = os.path.join(DATA_DIR, "scanner_status.json")
DEX = "https://api.dexscreener.com/latest/dex/tokens/"
RUG = "https://api.rugcheck.xyz/v1/tokens/{}/report/summary"
RPC = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
PUMPPORTAL_WS = "wss://pumpportal.fun/api/data"
TIMEOUT = float(os.getenv("HTTP_TIMEOUT_SECONDS", "15"))
MAX_WORKERS = max(1, min(12, int(os.getenv("SCANNER_WORKERS", "4"))))
POOL = ThreadPoolExecutor(max_workers=MAX_WORKERS)
LOCK = threading.RLock()
SEEN_LOCK = threading.Lock()
SEEN = set()
SESSION = requests.Session()
# Keep RPC load gentle on free-tier endpoints. Requests are paced and limited
# globally across scanner worker threads.
RPC_MAX_CONCURRENT = max(1, min(4, int(os.getenv("RPC_MAX_CONCURRENT", "2"))))
RPC_MIN_INTERVAL = max(0.0, float(os.getenv("RPC_MIN_INTERVAL_MS", "250")) / 1000.0)
RPC_BATCH_SIZE = max(1, min(10, int(os.getenv("HOLDER_RPC_BATCH_SIZE", "5"))))
RPC_SEMAPHORE = threading.BoundedSemaphore(RPC_MAX_CONCURRENT)
RPC_PACE_LOCK = threading.Lock()
RPC_LAST_REQUEST = 0.0
HOLDER_CACHE_TTL = max(60, int(os.getenv("HOLDER_CACHE_TTL_SECONDS", "900")))
HOLDER_CACHE = {}
HOLDER_CACHE_LOCK = threading.Lock()


def now(): return datetime.now(timezone.utc).isoformat()


def _atomic_json(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as f: json.dump(value, f, indent=2)
    os.replace(temp, path)


def load_db():
    try:
        with LOCK:
            if not os.path.exists(DB): return {}
            with open(DB, "r", encoding="utf-8") as f:
                obj = json.load(f)
            return obj if isinstance(obj, dict) else {}
    except Exception as exc:
        logging.warning("Could not read token database: %s", exc)
        return {}


def save_db(db):
    with LOCK: _atomic_json(DB, db)


def update_status(**changes):
    os.makedirs(DATA_DIR, exist_ok=True)
    try:
        with LOCK:
            current = {}
            if os.path.exists(STATUS_FILE):
                with open(STATUS_FILE, "r", encoding="utf-8") as f: current = json.load(f)
            current.update(changes)
            current["heartbeat_at"] = now()
            _atomic_json(STATUS_FILE, current)
    except Exception as exc: logging.warning("Status update failed: %s", exc)


def rpc_call(method, params, attempts=4):
    """Call the configured RPC without leaking its credential-bearing URL."""
    global RPC_LAST_REQUEST
    payload = {"jsonrpc":"2.0", "id":1, "method":method, "params":params}
    last = None
    for attempt in range(attempts):
        try:
            with RPC_SEMAPHORE:
                with RPC_PACE_LOCK:
                    wait = RPC_MIN_INTERVAL - (time.monotonic() - RPC_LAST_REQUEST)
                    if wait > 0:
                        time.sleep(wait)
                    RPC_LAST_REQUEST = time.monotonic()
                response = SESSION.post(RPC, json=payload, timeout=TIMEOUT)
            # Avoid requests' default HTTPError text because it includes the full
            # endpoint URL, which contains the QuickNode credential.
            if response.status_code >= 400:
                raise RuntimeError(f"RPC HTTP {response.status_code}")
            body = response.json()
            if body.get("error"):
                err = body["error"]
                code = err.get("code") if isinstance(err, dict) else None
                message = err.get("message", "RPC error") if isinstance(err, dict) else "RPC error"
                raise RuntimeError(f"RPC error {code}: {message}")
            return body.get("result")
        except Exception as exc:
            last = exc
            # A 413 is a request-size issue; retrying the same payload cannot help.
            if "413" in str(exc):
                break
            if attempt < attempts - 1:
                delay = min(10.0, 1.5 * (2 ** attempt)) + random.uniform(0, 0.35)
                time.sleep(delay)
    raise RuntimeError(str(last or "RPC request failed"))


def authority_data(mint):
    """Return active authority booleans. True=active, False=revoked, None=unknown."""
    try:
        result = rpc_call("getAccountInfo", [mint, {"encoding":"jsonParsed"}])
        value = (result or {}).get("value")
        if not value: return None, None, "Mint account not found"
        parsed = (((value.get("data") or {}).get("parsed") or {}).get("info") or {})
        # The parsed mint authority fields are null after revocation. Do not invert these.
        if "mintAuthority" not in parsed or "freezeAuthority" not in parsed:
            return None, None, "RPC did not return parsed mint authority fields"
        mint_active = parsed.get("mintAuthority") is not None
        freeze_active = parsed.get("freezeAuthority") is not None
        return mint_active, freeze_active, None
    except Exception as exc:
        logging.warning("RPC authority check failed for %s: %s", mint, exc)
        return None, None, str(exc)


def _fetch_account_batch(addresses):
    """Fetch a small group of token accounts; split further if provider says 413."""
    if not addresses:
        return []
    try:
        result = rpc_call("getMultipleAccounts", [addresses, {"encoding":"jsonParsed", "commitment":"confirmed"}])
        return (result or {}).get("value") or []
    except Exception as exc:
        if "413" in str(exc) and len(addresses) > 1:
            middle = max(1, len(addresses) // 2)
            return _fetch_account_batch(addresses[:middle]) + _fetch_account_batch(addresses[middle:])
        raise


def holder_data(mint):
    """Estimate top-10 owner concentration with small RPC batches and short cache."""
    now_mono = time.monotonic()
    with HOLDER_CACHE_LOCK:
        cached = HOLDER_CACHE.get(mint)
        if cached and now_mono - cached[0] < HOLDER_CACHE_TTL:
            # Return a JSON-safe copy so callers cannot mutate the cache.
            return json.loads(json.dumps(cached[1]))
    try:
        largest = rpc_call("getTokenLargestAccounts", [mint, {"commitment":"confirmed"}])
        values = ((largest or {}).get("value") or [])
        if not values:
            result = (None, [], "No largest token accounts returned")
        else:
            addresses = [x.get("address") for x in values[:20] if x.get("address")]
            accounts = []
            for offset in range(0, len(addresses), RPC_BATCH_SIZE):
                accounts.extend(_fetch_account_batch(addresses[offset:offset + RPC_BATCH_SIZE]))
            supply_result = rpc_call("getTokenSupply", [mint, {"commitment":"confirmed"}])
            supply_info = (supply_result or {}).get("value") or {}
            total_supply = int(supply_info.get("amount") or 0)
            if total_supply <= 0:
                result = (None, [], "Token supply unavailable")
            else:
                by_owner = {}
                for entry, account in zip(values[:len(accounts)], accounts):
                    try:
                        info = (((account or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
                        owner = info.get("owner")
                        amount = int(((info.get("tokenAmount") or {}).get("amount")) or (entry.get("amount") or 0))
                        if owner:
                            by_owner[owner] = by_owner.get(owner, 0) + amount
                    except Exception:
                        continue
                if not by_owner:
                    result = (None, [], "Owner addresses unavailable in parsed RPC response")
                else:
                    ranked = sorted(by_owner.items(), key=lambda kv: kv[1], reverse=True)
                    top10_sum = sum(amount for _, amount in ranked[:10])
                    pct = round((top10_sum / total_supply) * 100, 4)
                    holders = [{"owner": owner, "estimated_percent": round(amount / total_supply * 100, 4)} for owner, amount in ranked[:10]]
                    result = (pct, holders, "Estimate based on largest token accounts returned by RPC; not a complete holder census")
        with HOLDER_CACHE_LOCK:
            HOLDER_CACHE[mint] = (time.monotonic(), result)
        return result
    except Exception as exc:
        logging.warning("Holder check failed for %s: %s", mint, exc)
        result = (None, [], str(exc))
        # Briefly cache failures to prevent hammering a rate-limited endpoint.
        with HOLDER_CACHE_LOCK:
            HOLDER_CACHE[mint] = (time.monotonic(), result)
        return result


def watchlist_data(holders):
    wallets = [x.strip() for x in os.getenv("SMART_MONEY_WALLETS", "").split(",") if x.strip()]
    if not wallets: return [], "watchlist_not_configured"
    owners = {x.get("owner") for x in holders}
    matches = sorted(set(wallets) & owners)
    return matches, "checked_largest_identified_owners"


def rugcheck(mint):
    try:
        headers = {}
        key = os.getenv("RUGCHECK_API_KEY")
        if key: headers["Authorization"] = f"Bearer {key}"
        r = SESSION.get(RUG.format(mint), headers=headers, timeout=TIMEOUT)
        if r.status_code != 200: return None, [], f"HTTP {r.status_code}"
        body = r.json()
        risks = body.get("risks") or []
        normalized = []
        for risk in risks:
            if isinstance(risk, dict): normalized.append({"name":risk.get("name"), "level":risk.get("level"), "description":risk.get("description")})
        score = body.get("score")
        return score, normalized, "available"
    except Exception as exc: return None, [], str(exc)


def dex_data(mint):
    r = SESSION.get(DEX + mint, timeout=TIMEOUT)
    r.raise_for_status()
    pairs = [p for p in (r.json().get("pairs") or []) if p.get("chainId") == "solana"]
    if not pairs: return None
    pair = max(pairs, key=lambda p: ((p.get("liquidity") or {}).get("usd") or 0))
    tx = (pair.get("txns") or {}).get("h1") or {}
    volume = (pair.get("volume") or {}).get("h1") or 0
    buys, sells = tx.get("buys") or 0, tx.get("sells") or 0
    liquidity = (pair.get("liquidity") or {}).get("usd") or 0
    activity = (4 if liquidity >= 10000 else 0) + (4 if buys > sells and buys+sells >= 10 else 0) + (3 if volume > 0 and liquidity > 0 and volume/liquidity < 20 else 0) + (4 if buys+sells >= 30 else 0)
    base = pair.get("baseToken") or {}
    return {"pair_address":pair.get("pairAddress"), "dex_id":pair.get("dexId"), "url":pair.get("url"), "price_usd":pair.get("priceUsd"), "liquidity_usd":liquidity, "market_cap":pair.get("marketCap") or pair.get("fdv"), "volume_h1":volume, "buys_h1":buys, "sells_h1":sells, "base_name":base.get("name"), "symbol":base.get("symbol"), "created_at":pair.get("pairCreatedAt"), "organic_activity_score":min(15, activity)}


def guardian_messages(item):
    messages = []
    if item.get("mint_authority") is True: messages.append("Mint authority is active; additional tokens may be minted.")
    elif item.get("mint_authority") is None: messages.append("Mint authority could not be verified.")
    if item.get("freeze_authority") is True: messages.append("Freeze authority is active; token accounts may be frozen.")
    elif item.get("freeze_authority") is None: messages.append("Freeze authority could not be verified.")
    if item.get("top10_pct") is None: messages.append("Top-holder concentration could not be verified.")
    if item.get("smart_money_data_status") == "watchlist_not_configured": messages.append("No public wallet watchlist configured; wallet overlap is not assessed.")
    if item.get("rugcheck_status") != "available": messages.append("RugCheck data unavailable; this is not a safety pass.")
    return messages


def enrich(mint, previous=None):
    item = dict(previous or {})
    item["mint"] = mint
    try:
        dex = dex_data(mint)
        if dex: item.update(dex); item["dex_status"] = "verified_pair"
        else: item["dex_status"] = "pending_pair"
    except Exception as exc:
        item["dex_status"] = "lookup_error"; item["dex_error"] = str(exc)
    mint_active, freeze_active, authority_error = authority_data(mint)
    item.update({"mint_authority":mint_active, "freeze_authority":freeze_active, "authority_error":authority_error})
    top10, holders, holder_error = holder_data(mint)
    item.update({"top10_pct":top10, "top_holders":holders, "holder_data_status":"available" if top10 is not None else "unavailable", "holder_error":holder_error})
    matches, watch_status = watchlist_data(holders)
    item.update({"watchlist_matches":matches, "watchlist_match_count":len(matches), "smart_money_data_status":watch_status, "verified_smart_money_score":0, "smart_money_note":"Watchlist overlap is not proof of profitability or trading skill."})
    rug_score, risks, rug_status = rugcheck(mint)
    item.update({"rugcheck_score":rug_score, "rugcheck_risks":risks, "rugcheck_status":rug_status, "rugcheck_critical_risks":[x for x in risks if str(x.get("level", "")).lower() in ("danger", "critical")], "critical_security_failure":any(str(x.get("level", "")).lower() in ("danger", "critical") for x in risks)})
    item.setdefault("narrative_score", 0); item.setdefault("graduation_score", 0)
    item["data_note"] = "Unknown data is not treated as safe. Holder concentration is an estimate from largest RPC token accounts, not a complete census."
    item["guardian_diagnostics"] = guardian_messages(item)
    item["scoring"] = score_token(item)
    item["updated_at"] = now()
    return item


def process_mint(mint):
    if not isinstance(mint, str) or not mint.strip(): return
    mint = mint.strip()
    try:
        db = load_db()
        previous = db.get(mint, {})
        # Save a record immediately, even when DEX Screener has not indexed a pair.
        if not previous:
            previous = {"mint":mint, "base_name":"Pending metadata", "symbol":"—", "dex_status":"pending_pair", "scoring":{"total":0,"decision":"PENDING"}, "discovered_at":now()}
            db[mint] = previous; save_db(db)
        item = enrich(mint, previous)
        db = load_db(); db[mint] = item; save_db(db)
        update_status(last_token_at=item["updated_at"], last_enriched_mint=mint, last_error=None)
        logging.info("Updated %s dex=%s score=%s", mint, item.get("dex_status"), item.get("scoring", {}).get("total"))
    except Exception as exc:
        logging.exception("Token processing failed for %s", mint)
        update_status(last_error=f"{mint}: {exc}")
    finally:
        with SEEN_LOCK: SEEN.discard(mint)


def submit_mint(mint):
    if not isinstance(mint, str) or not mint.strip(): return
    mint = mint.strip()
    with SEEN_LOCK:
        if mint in SEEN: return
        SEEN.add(mint)
    try: POOL.submit(process_mint, mint)
    except Exception:
        with SEEN_LOCK: SEEN.discard(mint)
        logging.exception("Could not queue token %s", mint)


async def run_listener():
    while True:
        try:
            async with websockets.connect(PUMPPORTAL_WS, ping_interval=20, ping_timeout=20, close_timeout=10) as ws:
                await ws.send(json.dumps({"method":"subscribeNewToken"}))
                update_status(pumpportal="connected", scanner="running", last_error=None)
                logging.info("Connected to PumpPortal new-token feed")
                async for raw in ws:
                    update_status(pumpportal="connected", scanner="running")
                    try:
                        message = json.loads(raw)
                        if message.get("mint"): submit_mint(message["mint"])
                    except Exception: logging.exception("Could not process PumpPortal message")
        except asyncio.CancelledError: raise
        except Exception as exc:
            update_status(pumpportal="reconnecting", scanner="running", last_error=str(exc))
            logging.warning("PumpPortal disconnected: %s; reconnecting shortly", exc)
            await asyncio.sleep(8)


def periodic_refresh():
    interval = max(45, int(os.getenv("SCAN_INTERVAL_SECONDS", "180")))
    while True:
        time.sleep(interval)
        update_status(scanner="running")
        try:
            for mint in list(load_db().keys())[:80]: submit_mint(mint)
        except Exception: logging.exception("Periodic refresh failed")


def start():
    os.makedirs(DATA_DIR, exist_ok=True)
    update_status(scanner="starting", pumpportal="connecting", watched_wallet_count=len([x for x in os.getenv("SMART_MONEY_WALLETS", "").split(",") if x.strip()]))
    logging.info("Starting read-only V6.2 scanner; DB=%s; RPC provider configured=%s; RPC batch size=%s; RPC concurrency=%s", DB, bool(os.getenv("SOLANA_RPC_URL")), RPC_BATCH_SIZE, RPC_MAX_CONCURRENT)
    threading.Thread(target=periodic_refresh, daemon=True).start()
    asyncio.run(run_listener())

if __name__ == "__main__": start()
