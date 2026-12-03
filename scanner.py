import os, time, json, asyncio, logging, threading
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
HEARTBEAT = os.path.join(DATA_DIR, "scanner_status.json")
DEX = "https://api.dexscreener.com/latest/dex/tokens/"
RUG = "https://api.rugcheck.xyz/v1/tokens/{}/report/summary"
RPC = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
WS_URL = "wss://pumpportal.fun/api/data"
LOCK = threading.RLock()
SEEN_LOCK = threading.Lock()
SEEN = set()
POOL = ThreadPoolExecutor(max_workers=max(2, int(os.getenv("SCANNER_WORKERS", "5"))))
WATCHLIST = {x.strip() for x in os.getenv("SMART_MONEY_WALLETS", "").split(",") if x.strip()}
SESSION = requests.Session()

def now():
    return datetime.now(timezone.utc).isoformat()

def ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)

def write_json_atomic(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, indent=2)
    os.replace(tmp, path)

def load_db():
    try:
        ensure_data_dir()
        with LOCK:
            if not os.path.exists(DB):
                return {}
            with open(DB, "r", encoding="utf-8") as f:
                value = json.load(f)
            return value if isinstance(value, dict) else {}
    except Exception as exc:
        logging.warning("Database read failed: %s", exc)
        return {}

def save_db(db):
    write_json_atomic(DB, db)

def status_update(**fields):
    ensure_data_dir()
    current = {}
    try:
        if os.path.exists(HEARTBEAT):
            with open(HEARTBEAT, "r", encoding="utf-8") as f:
                current = json.load(f)
    except Exception:
        current = {}
    current.update(fields)
    current["updated_at"] = now()
    try:
        write_json_atomic(HEARTBEAT, current)
    except Exception as exc:
        logging.warning("Guardian status write failed: %s", exc)

def rpc_call(method, params):
    payload = {"jsonrpc":"2.0","id":1,"method":method,"params":params}
    response = SESSION.post(RPC, json=payload, timeout=15)
    response.raise_for_status()
    body = response.json()
    if body.get("error"):
        raise RuntimeError(str(body["error"]))
    return body.get("result")

def token_authorities(mint):
    try:
        result = rpc_call("getAccountInfo", [mint, {"encoding":"jsonParsed"}])
        value = (result or {}).get("value")
        if not value:
            return None, None
        info = value.get("data", {}).get("parsed", {}).get("info", {})
        return info.get("mintAuthority") is None, info.get("freezeAuthority") is None
    except Exception as exc:
        logging.info("RPC authority lookup unavailable for %s: %s", mint, exc)
        return None, None

def holder_intelligence(mint):
    """Estimate top-10 owner concentration; aggregates largest token accounts by owner."""
    try:
        largest = rpc_call("getTokenLargestAccounts", [mint, {"commitment":"confirmed"}])
        entries = (largest or {}).get("value") or []
        supply_result = rpc_call("getTokenSupply", [mint, {"commitment":"confirmed"}])
        supply_info = (supply_result or {}).get("value") or {}
        supply = int(supply_info.get("amount") or 0)
        if not entries or supply <= 0:
            return {"top10_pct": None, "top_holders": [], "holder_data_status":"unavailable"}
        addresses = [x.get("address") for x in entries if x.get("address")]
        accounts = rpc_call("getMultipleAccounts", [addresses, {"encoding":"jsonParsed","commitment":"confirmed"}])
        values = (accounts or {}).get("value") or []
        by_owner = {}
        for entry, account in zip(entries, values):
            if not account:
                continue
            info = account.get("data", {}).get("parsed", {}).get("info", {})
            owner = info.get("owner")
            amount = int((info.get("tokenAmount") or {}).get("amount") or entry.get("amount") or 0)
            if owner:
                by_owner[owner] = by_owner.get(owner, 0) + amount
        ranked = sorted(by_owner.items(), key=lambda kv: kv[1], reverse=True)
        top10 = ranked[:10]
        pct = sum(amount for _, amount in top10) / supply * 100
        return {
            "top10_pct": round(pct, 3),
            "top_holders": [{"owner": owner, "pct": round(amount / supply * 100, 3)} for owner, amount in top10],
            "holder_data_status":"verified_rpc"
        }
    except Exception as exc:
        logging.info("Holder analysis unavailable for %s: %s", mint, exc)
        return {"top10_pct": None, "top_holders": [], "holder_data_status":"unavailable", "holder_error":str(exc)[:180]}

def smart_money_intelligence(holder_data):
    holders = holder_data.get("top_holders") or []
    matches = [h for h in holders if h.get("owner") in WATCHLIST]
    return {
        "watchlist_matches": matches,
        "watchlist_match_count": len(matches),
        "smart_money_data_status": "configured_watchlist" if WATCHLIST else "watchlist_not_configured",
        "verified_smart_money_score": min(20, len(matches) * 5) if WATCHLIST else 0,
        "smart_money_note": "Watchlist overlap only; this does not prove wallet profitability or trading skill."
    }

def rugcheck_data(mint):
    try:
        headers = {}
        key = os.getenv("RUGCHECK_API_KEY")
        if key:
            headers["Authorization"] = f"Bearer {key}"
        response = SESSION.get(RUG.format(mint), headers=headers, timeout=15)
        if response.status_code != 200:
            return {"rugcheck_score":None, "rugcheck_status":f"http_{response.status_code}", "rugcheck_risks":[]}
        body = response.json()
        risks = body.get("risks") or []
        severe = []
        for risk in risks:
            level = str(risk.get("level") or risk.get("severity") or "").lower()
            if level in ("danger", "critical"):
                severe.append(risk)
        return {
            "rugcheck_score": body.get("score"),
            "rugcheck_status":"available",
            "rugcheck_risks": risks[:30],
            "rugcheck_critical_risks": severe,
        }
    except Exception as exc:
        return {"rugcheck_score":None, "rugcheck_status":"unavailable", "rugcheck_risks":[], "rugcheck_error":str(exc)[:180]}

def dex_data(mint):
    response = SESSION.get(DEX + mint, timeout=15)
    response.raise_for_status()
    pairs = [p for p in (response.json().get("pairs") or []) if p.get("chainId") == "solana"]
    if not pairs:
        return None
    pair = max(pairs, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0)
    h1 = pair.get("txns", {}).get("h1", {})
    buys, sells = h1.get("buys") or 0, h1.get("sells") or 0
    liq = (pair.get("liquidity") or {}).get("usd") or 0
    vol = (pair.get("volume") or {}).get("h1") or 0
    activity = (4 if liq >= 10000 else 0) + (4 if buys > sells and buys+sells >= 10 else 0)
    activity += (3 if vol > 0 and liq > 0 and vol/liq < 20 else 0) + (4 if buys+sells >= 30 else 0)
    base = pair.get("baseToken") or {}
    return {
        "mint":mint, "pair_address":pair.get("pairAddress"), "dex_id":pair.get("dexId"),
        "url":pair.get("url"), "price_usd":pair.get("priceUsd"),
        "liquidity_usd":liq, "market_cap":pair.get("marketCap") or pair.get("fdv"),
        "volume_h1":vol, "buys_h1":buys, "sells_h1":sells,
        "base_name":base.get("name"), "symbol":base.get("symbol"),
        "created_at":pair.get("pairCreatedAt"), "organic_activity_score":min(15, activity)
    }

def diagnose(item):
    issues = []
    if item.get("mint_authority") is True: issues.append("Mint authority is still active.")
    if item.get("freeze_authority") is True: issues.append("Freeze authority is still active.")
    if item.get("top10_pct") is None: issues.append("Top-holder concentration could not be verified.")
    elif item["top10_pct"] >= 35: issues.append("Top 10 owners hold at least 35% of supply.")
    elif item["top10_pct"] >= 20: issues.append("Top 10 owners hold at least 20% of supply.")
    if item.get("rugcheck_status") != "available": issues.append("RugCheck data unavailable; risk review is incomplete.")
    if item.get("rugcheck_critical_risks"): issues.append("RugCheck reported critical/danger risks.")
    if item.get("smart_money_data_status") == "watchlist_not_configured":
        issues.append("No user-supplied wallet watchlist configured; smart-money overlap is not assessed.")
    if not issues: issues.append("No configured high-severity checks triggered; this is not a safety guarantee.")
    return issues

def enrich(mint):
    data = dex_data(mint)
    if not data:
        return None
    mint_auth, freeze_auth = token_authorities(mint)
    holders = holder_intelligence(mint)
    smart = smart_money_intelligence(holders)
    rug = rugcheck_data(mint)
    data.update({
        "mint_authority":mint_auth, "freeze_authority":freeze_auth,
        "critical_security_failure":bool(rug.get("rugcheck_critical_risks")),
        "narrative_score":0, "graduation_score":0,
        "data_note":"Unknown data is not treated as safe. Wallet watchlist overlap is not proof of profitability.",
    })
    data.update(holders)
    data.update(smart)
    data.update(rug)
    data["guardian_diagnostics"] = diagnose(data)
    data["scoring"] = score_token(data)
    data["updated_at"] = now()
    return data

def process_mint(mint):
    try:
        item = enrich(mint)
        if not item:
            logging.info("No Solana DEX pair found yet for %s", mint)
            return
        with LOCK:
            db = load_db()
            db[mint] = item
            save_db(db)
        logging.info("Updated %s score=%s top10=%s%% watchlist_matches=%s",
                     mint, item["scoring"]["total"], item.get("top10_pct"),
                     item.get("watchlist_match_count", 0))
        status_update(last_token_at=now(), last_token=mint, last_error=None)
    except Exception as exc:
        logging.exception("Token processing failed for %s", mint)
        status_update(last_error=str(exc)[:300], last_error_at=now())
    finally:
        with SEEN_LOCK:
            SEEN.discard(mint)

def submit_mint(mint):
    if not isinstance(mint, str) or not mint.strip():
        return
    mint = mint.strip()
    with SEEN_LOCK:
        if mint in SEEN: return
        SEEN.add(mint)
    try:
        POOL.submit(process_mint, mint)
    except Exception:
        with SEEN_LOCK: SEEN.discard(mint)
        logging.exception("Could not queue mint %s", mint)

async def run_listener():
    delay = 5
    while True:
        try:
            async with websockets.connect(WS_URL, ping_interval=20, ping_timeout=20, close_timeout=10) as ws:
                await ws.send(json.dumps({"method":"subscribeNewToken"}))
                logging.info("Connected to PumpPortal new-token feed")
                status_update(pumpportal="connected", connected_at=now(), last_error=None)
                delay = 5
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                        if msg.get("mint"): submit_mint(msg["mint"])
                    except Exception:
                        logging.exception("PumpPortal message processing failed")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.warning("PumpPortal disconnected: %s", exc)
            status_update(pumpportal="disconnected", last_error=str(exc)[:300], last_error_at=now())
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

def heartbeat_loop():
    while True:
        status_update(scanner="running", heartbeat_at=now(), db_path=DB,
                      watchlist_configured=bool(WATCHLIST), watched_wallet_count=len(WATCHLIST))
        time.sleep(20)

def periodic_refresh():
    interval = max(60, int(os.getenv("SCAN_INTERVAL_SECONDS", "180")))
    while True:
        time.sleep(interval)
        try:
            for mint in list(load_db().keys())[:50]:
                submit_mint(mint)
        except Exception:
            logging.exception("Periodic refresh failed")

def start():
    ensure_data_dir()
    logging.info("Starting V6 read-only scanner; DB=%s", DB)
    threading.Thread(target=heartbeat_loop, daemon=True).start()
    threading.Thread(target=periodic_refresh, daemon=True).start()
    asyncio.run(run_listener())

if __name__ == "__main__":
    start()
