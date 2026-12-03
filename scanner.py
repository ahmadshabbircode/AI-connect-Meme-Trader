"""AI-connect Meme Trader V6.4 - read-only Solana token intelligence."""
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
PUMPFUN_COIN_API = "https://frontend-api-v3.pump.fun/coins/{}"
PUMPFUN_PROGRAM_ID = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
SYSTEM_PROGRAM_ID = "11111111111111111111111111111111"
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


def _fetch_token_account(address):
    """Fetch one parsed token account. Individual requests avoid oversized batch responses."""
    result = rpc_call("getAccountInfo", [address, {"encoding":"jsonParsed", "commitment":"confirmed"}])
    return (result or {}).get("value")


def _is_direct_pair_link(token_account, parsed_owner, pair_address):
    """Only mark exact address matches; never guess that a wallet is an LP or insider."""
    if not pair_address:
        return False
    return token_account == pair_address or parsed_owner == pair_address


def classify_owner_accounts(owners):
    """Best-effort classification of sampled owner accounts; never infer a human identity."""
    unique = list(dict.fromkeys(x for x in owners if x))[:10]
    result = {x: "unknown_owner_account" for x in unique}
    for start in range(0, len(unique), 5):
        batch = unique[start:start + 5]
        try:
            response = rpc_call("getMultipleAccounts", [batch, {"encoding": "base64", "commitment": "confirmed"}])
            values = (response or {}).get("value") or []
            if len(values) != len(batch):
                raise RuntimeError("Owner-account classification response was incomplete")
            for address, account in zip(batch, values):
                if not account:
                    result[address] = "account_not_found"
                    continue
                program_owner = account.get("owner")
                if account.get("executable"):
                    label = "executable_program_account"
                elif program_owner == SYSTEM_PROGRAM_ID:
                    label = "system_owned_wallet_account"
                elif program_owner == PUMPFUN_PROGRAM_ID:
                    label = "pump_fun_program_owned_account"
                elif program_owner:
                    label = "other_program_owned_account"
                else:
                    label = "unknown_owner_account"
                result[address] = label
        except Exception:
            # Small individual requests are a fallback for providers that reject batches.
            for address in batch:
                try:
                    account = _fetch_token_account(address)
                    if not account:
                        result[address] = "account_not_found"
                        continue
                    program_owner = account.get("owner")
                    if account.get("executable"):
                        label = "executable_program_account"
                    elif program_owner == SYSTEM_PROGRAM_ID:
                        label = "system_owned_wallet_account"
                    elif program_owner == PUMPFUN_PROGRAM_ID:
                        label = "pump_fun_program_owned_account"
                    elif program_owner:
                        label = "other_program_owned_account"
                    else:
                        label = "unknown_owner_account"
                    result[address] = label
                except Exception:
                    pass
    return result


def pumpfun_curve_data(mint):
    """Best-effort Pump.fun public metadata. Missing/changed API fields remain unknown."""
    try:
        response = SESSION.get(PUMPFUN_COIN_API.format(mint), timeout=8)
        if response.status_code != 200:
            return {"status": "unavailable", "bonding_curve_status": "unknown", "graduation_status": "unknown", "pool_address": None, "error": f"HTTP {response.status_code}"}
        body = response.json()
        returned_mint = body.get("mint") or body.get("address")
        if returned_mint and returned_mint != mint:
            return {"status": "unverified", "bonding_curve_status": "unknown", "graduation_status": "unknown", "pool_address": None, "error": "Pump.fun API mint did not match requested mint"}
        complete = body.get("complete")
        pool = body.get("raydium_pool") or body.get("pool")
        if complete is True:
            curve_status, graduation = "completed_or_migrated", "graduated_reported"
        elif complete is False:
            curve_status, graduation = "active_bonding_curve_reported", "not_graduated_reported"
        else:
            curve_status, graduation = "unknown", "unknown"
        return {"status": "available", "bonding_curve_status": curve_status, "graduation_status": graduation,
                "pool_address": pool, "pumpfun_api_complete": complete,
                "pumpfun_market_cap_usd": body.get("usd_market_cap"),
                "pumpfun_bonding_curve_address": body.get("bonding_curve"), "error": None}
    except Exception as exc:
        return {"status": "unavailable", "bonding_curve_status": "unknown", "graduation_status": "unknown", "pool_address": None, "error": str(exc)[:180]}


def holder_data(mint, pair_address=None):
    """Estimate largest identified owners; separately report exact pair-linked accounts.

    This is an estimate from the 20 largest token accounts, not a complete beneficial-owner
    census. A DEX pair address match is only a direct association, not general LP detection.
    """
    now_mono = time.monotonic()
    cache_key = f"{mint}:{pair_address or ''}"
    with HOLDER_CACHE_LOCK:
        cached = HOLDER_CACHE.get(cache_key)
        if cached and now_mono - cached[0] < HOLDER_CACHE_TTL:
            return json.loads(json.dumps(cached[1]))
    try:
        largest = rpc_call("getTokenLargestAccounts", [mint, {"commitment":"confirmed"}])
        values = ((largest or {}).get("value") or [])[:20]
        if not values:
            result = {"top10_pct":None,"raw_top10_pct":None,"top10_ex_pair_linked_pct":None,
                      "holders":[],"status":"unavailable","error":"No largest token accounts returned",
                      "accounts_checked":0,"accounts_expected":0,"pair_linked_accounts":[]}
        else:
            supply_result = rpc_call("getTokenSupply", [mint, {"commitment":"confirmed"}])
            total_supply = int((((supply_result or {}).get("value") or {}).get("amount")) or 0)
            if total_supply <= 0:
                raise RuntimeError("Token supply unavailable")
            rows=[]
            errors=[]
            # One small account response per request avoids oversized getMultipleAccounts payloads.
            for entry in values:
                token_account = entry.get("address")
                if not token_account:
                    errors.append("Largest-account response omitted an address")
                    continue
                try:
                    account = _fetch_token_account(token_account)
                    if not account:
                        errors.append("One largest token account was unavailable")
                        continue
                    info = (((account.get("data") or {}).get("parsed") or {}).get("info") or {})
                    owner = info.get("owner")
                    token_amount = int((((info.get("tokenAmount") or {}).get("amount")) or entry.get("amount") or 0))
                    if not owner:
                        errors.append("Parsed token account did not include its owner")
                        continue
                    rows.append({"token_account":token_account,"owner":owner,"amount":token_amount,
                                 "pair_linked":_is_direct_pair_link(token_account, owner, pair_address)})
                except Exception as exc:
                    errors.append(str(exc))
            # Never turn a partial sample into a confident concentration percentage.
            if len(rows) != len(values):
                result = {"top10_pct":None,"raw_top10_pct":None,"top10_ex_pair_linked_pct":None,
                          "holders":[],"status":"partial","error":errors[0] if errors else "Incomplete account sample",
                          "accounts_checked":len(rows),"accounts_expected":len(values),"pair_linked_accounts":[]}
            else:
                owner_classes = classify_owner_accounts([row["owner"] for row in rows])
                by_owner={}
                for row in rows:
                    key=row["owner"]
                    if key not in by_owner:
                        by_owner[key]={"amount":0,"pair_linked":False,"token_accounts":0}
                    by_owner[key]["amount"] += row["amount"]
                    by_owner[key]["pair_linked"] = by_owner[key]["pair_linked"] or row["pair_linked"]
                    by_owner[key]["token_accounts"] += 1
                    by_owner[key]["classification"] = owner_classes.get(key, "unknown_owner_account")
                ranked=sorted(by_owner.items(), key=lambda kv:kv[1]["amount"], reverse=True)
                raw_top10=sum(v["amount"] for _,v in ranked[:10]) / total_supply * 100
                # This removes only exact matches to the DEX pair address. It does not identify
                # all vaults, bonding curves, program PDAs, team wallets, or beneficial owners.
                non_pair=[(o,v) for o,v in ranked if not v["pair_linked"]]
                ex_pair_top10=sum(v["amount"] for _,v in non_pair[:10]) / total_supply * 100
                pair_linked=[o for o,v in ranked if v["pair_linked"]]
                holders=[{"owner":o,"estimated_percent":round(v["amount"]/total_supply*100,4),
                          "token_accounts_in_sample":v["token_accounts"],
                          "classification":"direct_pair_address_match" if v["pair_linked"] else v.get("classification", "unknown_owner_account")}
                         for o,v in ranked[:10]]
                result={"top10_pct":round(ex_pair_top10,4),"raw_top10_pct":round(raw_top10,4),
                        "top10_ex_pair_linked_pct":round(ex_pair_top10,4),"holders":holders,
                        "status":"available","error":"Estimate from 20 largest token accounts; only exact DEX pair-address matches excluded. Not a complete holder or beneficial-owner census.",
                        "accounts_checked":len(rows),"accounts_expected":len(values),"pair_linked_accounts":pair_linked}
        with HOLDER_CACHE_LOCK:
            HOLDER_CACHE[cache_key]=(time.monotonic(),result)
        return json.loads(json.dumps(result))
    except Exception as exc:
        logging.warning("Holder check failed for %s: %s", mint, str(exc).split("https://",1)[0].strip())
        result={"top10_pct":None,"raw_top10_pct":None,"top10_ex_pair_linked_pct":None,
                "holders":[],"status":"unavailable","error":str(exc),"accounts_checked":0,
                "accounts_expected":0,"pair_linked_accounts":[]}
        with HOLDER_CACHE_LOCK:
            HOLDER_CACHE[cache_key]=(time.monotonic(),result)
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
    # Require the queried mint to be one of the pair's two token addresses.
    pairs = [p for p in pairs if mint in ((p.get("baseToken") or {}).get("address"), (p.get("quoteToken") or {}).get("address"))]
    if not pairs: return None
    pair = max(pairs, key=lambda p: ((p.get("liquidity") or {}).get("usd") or 0))
    tx = (pair.get("txns") or {}).get("h1") or {}
    volume = (pair.get("volume") or {}).get("h1") or 0
    buys, sells = tx.get("buys") or 0, tx.get("sells") or 0
    liquidity_obj = pair.get("liquidity") or {}
    liquidity = liquidity_obj.get("usd")
    liquidity_status = "positive_reported" if isinstance(liquidity, (int, float)) and liquidity > 0 else ("zero_reported" if liquidity == 0 else "missing")
    activity = (4 if (liquidity or 0) >= 10000 else 0) + (4 if buys > sells and buys+sells >= 10 else 0) + (3 if volume > 0 and (liquidity or 0) > 0 and volume/(liquidity or 1) < 20 else 0) + (4 if buys+sells >= 30 else 0)
    base, quote = pair.get("baseToken") or {}, pair.get("quoteToken") or {}
    return {"pair_address":pair.get("pairAddress"), "dex_id":pair.get("dexId"), "url":pair.get("url"), "price_usd":pair.get("priceUsd"),
            "liquidity_usd":liquidity, "liquidity_status":liquidity_status,
            "liquidity_base":liquidity_obj.get("base"), "liquidity_quote":liquidity_obj.get("quote"),
            "market_cap":pair.get("marketCap") or pair.get("fdv"), "volume_h1":volume, "buys_h1":buys, "sells_h1":sells,
            "base_name":base.get("name"), "symbol":base.get("symbol"), "base_token_address":base.get("address"),
            "quote_token_address":quote.get("address"), "pair_labels":pair.get("labels") or [],
            "created_at":pair.get("pairCreatedAt"), "organic_activity_score":min(15, activity)}

def guardian_messages(item):
    messages=[]
    if item.get("mint_authority") is True: messages.append("Mint authority is active; additional tokens may be minted.")
    elif item.get("mint_authority") is None: messages.append("Mint authority could not be verified.")
    if item.get("freeze_authority") is True: messages.append("Freeze authority is active; token accounts may be frozen.")
    elif item.get("freeze_authority") is None: messages.append("Freeze authority could not be verified.")
    if item.get("holder_data_status") != "available": messages.append("Holder sample is incomplete or unavailable; concentration is not verified.")
    if item.get("pair_linked_accounts"): messages.append("One or more largest owners exactly match the DEX pair address; this is a direct address match, not full liquidity-pool identification.")
    if item.get("pumpfun_api_status") != "available": messages.append("Pump.fun curve/graduation metadata is unavailable or unverified; graduation status remains unknown.")
    if item.get("bonding_curve_status") == "active_bonding_curve_reported": messages.append("Pump.fun API reports an active bonding curve; this status is provider-reported, not independently verified on-chain.")
    if item.get("graduation_status") == "graduated_reported": messages.append("Pump.fun API reports graduation; verify the migrated pool and liquidity separately.")
    if item.get("liquidity_status") == "missing": messages.append("DEX liquidity field is missing; available liquidity cannot be verified.")
    if item.get("liquidity_usd") is not None and float(item.get("liquidity_usd") or 0) <= 0: messages.append("DEX reports zero or unavailable USD liquidity; a verified pair does not guarantee usable liquidity.")
    if item.get("pair_timestamp_status") == "future_or_invalid": messages.append("DEX pair creation timestamp is in the future or invalid; age data is not trusted.")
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
    curve = pumpfun_curve_data(mint)
    item.update({"pumpfun_api_status":curve.get("status"), "bonding_curve_status":curve.get("bonding_curve_status"),
                 "graduation_status":curve.get("graduation_status"), "pumpfun_pool_address":curve.get("pool_address"),
                 "pumpfun_bonding_curve_address":curve.get("pumpfun_bonding_curve_address"),
                 "pumpfun_market_cap_usd":curve.get("pumpfun_market_cap_usd"), "pumpfun_api_error":curve.get("error")})
    # A DEX pair and a Pump.fun-reported pool are cross-references only; never equate them automatically.
    if item.get("pumpfun_pool_address") and item.get("pair_address"):
        item["pumpfun_pool_pair_match"] = item.get("pumpfun_pool_address") == item.get("pair_address")
    else:
        item["pumpfun_pool_pair_match"] = None
    mint_active, freeze_active, authority_error = authority_data(mint)
    item.update({"mint_authority":mint_active, "freeze_authority":freeze_active, "authority_error":authority_error})
    pair_address=item.get("pair_address")
    h=holder_data(mint, pair_address)
    holders=h.get("holders") or []
    item.update({"top10_pct":h.get("top10_pct"), "raw_top10_pct":h.get("raw_top10_pct"),
                 "top10_ex_pair_linked_pct":h.get("top10_ex_pair_linked_pct"),
                 "top_holders":holders, "holder_data_status":h.get("status"),
                 "holder_error":h.get("error"), "holder_accounts_checked":h.get("accounts_checked"),
                 "holder_accounts_expected":h.get("accounts_expected"),
                 "pair_linked_accounts":h.get("pair_linked_accounts") or []})
    matches, watch_status = watchlist_data(holders)
    item.update({"watchlist_matches":matches, "watchlist_match_count":len(matches), "smart_money_data_status":watch_status, "verified_smart_money_score":0, "smart_money_note":"Watchlist overlap is not proof of profitability or trading skill."})
    rug_score, risks, rug_status = rugcheck(mint)
    item.update({"rugcheck_score":rug_score, "rugcheck_risks":risks, "rugcheck_status":rug_status, "rugcheck_critical_risks":[x for x in risks if str(x.get("level", "")).lower() in ("danger", "critical")], "critical_security_failure":any(str(x.get("level", "")).lower() in ("danger", "critical") for x in risks)})
    item.setdefault("narrative_score", 0); item.setdefault("graduation_score", 0)
    # Validate DEX pair creation time; future timestamps are not used as token-age evidence.
    created=item.get("created_at")
    try:
        created_seconds=float(created)/1000 if float(created)>10_000_000_000 else float(created)
        item["pair_timestamp_status"] = "future_or_invalid" if created_seconds > time.time()+300 or created_seconds <= 0 else "valid"
    except (TypeError, ValueError):
        item["pair_timestamp_status"] = "unknown"
    item["data_note"] = "Holder concentration is an estimate from the 20 largest token accounts. Owner-account classification is best-effort RPC metadata, not beneficial-owner identity. Only exact DEX pair-address matches are separately marked; other pools, vaults, PDAs, insiders and beneficial ownership may remain unidentified."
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
    logging.info("Starting read-only V6.4 scanner; DB=%s; RPC provider configured=%s; RPC batch size=%s; RPC concurrency=%s", DB, bool(os.getenv("SOLANA_RPC_URL")), RPC_BATCH_SIZE, RPC_MAX_CONCURRENT)
    threading.Thread(target=periodic_refresh, daemon=True).start()
    asyncio.run(run_listener())

if __name__ == "__main__": start()
