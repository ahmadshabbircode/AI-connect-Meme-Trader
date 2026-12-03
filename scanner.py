import os
import time
import json
import asyncio
import logging
import threading
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

import requests
import websockets
from dotenv import load_dotenv

# This project keeps scanner.py and scoring.py in the repository root.
from scoring import score_token

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB = os.getenv("TOKEN_DB_PATH", os.path.join(DATA_DIR, "tokens.json"))

DEX = "https://api.dexscreener.com/latest/dex/tokens/"
RUG = "https://api.rugcheck.xyz/v1/tokens/{}/report/summary"
RPC = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
PUMPPORTAL_WS = "wss://pumpportal.fun/api/data"

LOCK = threading.RLock()
SEEN_LOCK = threading.Lock()
SEEN = set()
MAX_WORKERS = max(2, int(os.getenv("SCANNER_WORKERS", "6")))
POOL = ThreadPoolExecutor(max_workers=MAX_WORKERS)


def load_db():
    """Load the local JSON token database; return an empty dict if not present."""
    try:
        with LOCK:
            os.makedirs(os.path.dirname(DB), exist_ok=True)
            if not os.path.exists(DB):
                return {}
            with open(DB, "r", encoding="utf-8") as file:
                data = json.load(file)
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        logging.warning("Could not read token database: %s", exc)
        return {}


def save_db(db):
    """Atomically save the local JSON token database."""
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    temp_path = DB + ".tmp"
    with LOCK:
        with open(temp_path, "w", encoding="utf-8") as file:
            json.dump(db, file, indent=2)
        os.replace(temp_path, DB)


def solana_authorities(mint):
    """Return (mint_authority_revoked, freeze_authority_revoked); None means unknown."""
    try:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getAccountInfo",
            "params": [mint, {"encoding": "jsonParsed"}],
        }
        response = requests.post(RPC, json=payload, timeout=12)
        response.raise_for_status()
        value = response.json().get("result", {}).get("value")
        if not value:
            return None, None

        info = value.get("data", {}).get("parsed", {}).get("info", {})
        return (
            info.get("mintAuthority") is None,
            info.get("freezeAuthority") is None,
        )
    except Exception as exc:
        logging.warning("RPC authority check failed for %s: %s", mint, exc)
        return None, None


def rugcheck(mint):
    try:
        headers = {}
        api_key = os.getenv("RUGCHECK_API_KEY")
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        response = requests.get(RUG.format(mint), headers=headers, timeout=12)
        if response.status_code == 200:
            return response.json().get("score")
        logging.info("RugCheck returned HTTP %s for %s", response.status_code, mint)
    except Exception as exc:
        logging.warning("RugCheck unavailable for %s: %s", mint, exc)
    return None


def dex_data(mint):
    response = requests.get(DEX + mint, timeout=12)
    response.raise_for_status()

    pairs = response.json().get("pairs") or []
    pairs = [pair for pair in pairs if pair.get("chainId") == "solana"]
    if not pairs:
        return None

    pair = max(
        pairs,
        key=lambda item: (item.get("liquidity") or {}).get("usd") or 0,
    )
    tx = pair.get("txns", {}).get("h1", {})
    volume = pair.get("volume", {}).get("h1") or 0
    buys = tx.get("buys") or 0
    sells = tx.get("sells") or 0
    liquidity = (pair.get("liquidity") or {}).get("usd") or 0

    activity = 0
    if liquidity >= 10000:
        activity += 4
    if buys > sells and buys + sells >= 10:
        activity += 4
    if volume > 0 and liquidity > 0 and volume / liquidity < 20:
        activity += 3
    if buys + sells >= 30:
        activity += 4

    base = pair.get("baseToken") or {}
    return {
        "pair_address": pair.get("pairAddress"),
        "dex_id": pair.get("dexId"),
        "url": pair.get("url"),
        "price_usd": pair.get("priceUsd"),
        "liquidity_usd": liquidity,
        "market_cap": pair.get("marketCap") or pair.get("fdv"),
        "volume_h1": volume,
        "buys_h1": buys,
        "sells_h1": sells,
        "base_name": base.get("name"),
        "symbol": base.get("symbol"),
        "created_at": pair.get("pairCreatedAt"),
        "organic_activity_score": min(15, activity),
    }


def enrich(mint, meta=None):
    data = dex_data(mint)
    if not data:
        return None

    mint_ok, freeze_ok = solana_authorities(mint)
    data.update({
        "mint": mint,
        "mint_authority": mint_ok,
        "freeze_authority": freeze_ok,
        "rugcheck_score": rugcheck(mint),
        "top10_pct": None,
        "verified_smart_money_score": 0,
        "narrative_score": 0,
        "graduation_score": 0,
        "critical_security_failure": False,
        "data_note": (
            "Holder concentration, smart-money, narrative and graduation "
            "scores require verified data sources; unknown values are not "
            "treated as a pass."
        ),
    })

    if meta:
        data.update(meta)

    data["scoring"] = score_token(data)
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    return data


def process_mint(mint):
    """Enrich one mint and safely update the local token database."""
    if not isinstance(mint, str) or not mint.strip():
        return

    mint = mint.strip()
    try:
        item = enrich(mint)
        if not item:
            logging.info("No Solana DEX pair found yet for %s", mint)
            return

        with LOCK:
            db = load_db()
            db[mint] = item
            save_db(db)

        total = item.get("scoring", {}).get("total", "unknown")
        logging.info("Updated %s score=%s", mint, total)
    except Exception:
        logging.exception("Token processing failed for %s", mint)
    finally:
        with SEEN_LOCK:
            SEEN.discard(mint)


def submit_mint(mint):
    """Avoid queuing duplicate jobs for the same mint."""
    if not isinstance(mint, str) or not mint.strip():
        return
    mint = mint.strip()

    with SEEN_LOCK:
        if mint in SEEN:
            return
        SEEN.add(mint)

    try:
        POOL.submit(process_mint, mint)
    except Exception:
        with SEEN_LOCK:
            SEEN.discard(mint)
        logging.exception("Could not queue token %s", mint)


async def run_listener():
    """Listen to PumpPortal new-token events and reconnect after disconnects."""
    while True:
        try:
            async with websockets.connect(
                PUMPPORTAL_WS,
                ping_interval=20,
                ping_timeout=20,
                close_timeout=10,
            ) as websocket:
                await websocket.send(json.dumps({"method": "subscribeNewToken"}))
                logging.info("Connected to PumpPortal new-token feed")

                async for raw_message in websocket:
                    try:
                        message = json.loads(raw_message)
                        mint = message.get("mint")
                        if mint:
                            submit_mint(mint)
                    except json.JSONDecodeError:
                        logging.warning("Ignoring invalid PumpPortal message")
                    except Exception:
                        logging.exception("Could not handle PumpPortal message")

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.warning("PumpPortal disconnected: %s; reconnecting in 8 seconds", exc)
            await asyncio.sleep(8)


def periodic_refresh():
    """Refresh previously discovered tokens periodically."""
    interval = max(30, int(os.getenv("SCAN_INTERVAL_SECONDS", "60")))
    while True:
        time.sleep(interval)
        try:
            with LOCK:
                mints = list(load_db().keys())
            for mint in mints[:80]:
                submit_mint(mint)
        except Exception:
            logging.exception("Periodic refresh failed")


def start():
    logging.info("Starting read-only Solana token scanner")
    logging.info("Token database path: %s", DB)
    threading.Thread(target=periodic_refresh, daemon=True).start()
    asyncio.run(run_listener())


if __name__ == "__main__":
    start()
