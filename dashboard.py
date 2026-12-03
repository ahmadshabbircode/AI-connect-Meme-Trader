import os, json
from datetime import datetime, timezone
import pandas as pd
import streamlit as st
from scanner import load_db

st.set_page_config(page_title="AI-connect Meme Trader V6", layout="wide")
st.title("🚀 AI-connect Meme Trader V6")
st.caption("Read-only Solana intelligence • AI Guardian diagnostics • holder concentration • wallet watchlist overlap • no trading/signing")

def read_status():
    path = os.path.join(os.path.dirname(__file__), "data", "scanner_status.json")
    try:
        with open(path, "r", encoding="utf-8") as f: return json.load(f)
    except Exception: return {}

status = read_status()
c1,c2,c3 = st.columns(3)
c1.metric("PumpPortal", status.get("pumpportal", "not confirmed"))
c2.metric("Scanner", status.get("scanner", "not confirmed"))
c3.metric("Watched wallets", status.get("watched_wallet_count", 0))
if status.get("last_error"): st.warning("Guardian latest error: " + str(status["last_error"]))
if status.get("heartbeat_at"): st.caption("Last scanner heartbeat (UTC): " + str(status["heartbeat_at"]))
if status.get("last_token_at"): st.caption("Last enriched token (UTC): " + str(status["last_token_at"]))

minimum = st.slider("Minimum score", 0, 100, 0)
if st.button("Refresh dashboard"): st.rerun()
data = list(load_db().values())
data = [x for x in data if (x.get("scoring") or {}).get("total", 0) >= minimum]
data.sort(key=lambda x:(x.get("scoring") or {}).get("total",0), reverse=True)
if not data:
    st.warning("No token records yet. Confirm the scanner worker is running and refresh.")
else:
    rows = []
    for x in data:
        rows.append({
            "Score":(x.get("scoring") or {}).get("total"),
            "Decision":(x.get("scoring") or {}).get("decision"),
            "Token":x.get("base_name"), "Symbol":x.get("symbol"),
            "Liquidity $":x.get("liquidity_usd"), "Volume 1h $":x.get("volume_h1"),
            "Buys 1h":x.get("buys_h1"), "Sells 1h":x.get("sells_h1"),
            "Top 10 owners %":x.get("top10_pct"), "Watchlist matches":x.get("watchlist_match_count",0),
            "Mint":x.get("mint")
        })
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    choices = [x.get("mint") for x in data if x.get("mint")]
    selected = st.selectbox("Inspect token", choices)
    item = next(x for x in data if x.get("mint") == selected)
    st.subheader(f'{item.get("base_name")} ({item.get("symbol")})')
    a,b,c = st.columns(3)
    a.metric("Heuristic score", (item.get("scoring") or {}).get("total",0))
    b.metric("Top 10 owner concentration", f'{item.get("top10_pct")}%' if item.get("top10_pct") is not None else "Unknown")
    c.metric("Watchlist matches", item.get("watchlist_match_count",0))
    st.write("**Guardian diagnostics**")
    for issue in item.get("guardian_diagnostics", []): st.write("• " + issue)
    st.write("**Scoring flags**")
    for flag in (item.get("scoring") or {}).get("flags", []): st.write("• " + flag)
    st.write("**Largest identified owners**")
    holders = item.get("top_holders") or []
    if holders: st.dataframe(pd.DataFrame(holders), use_container_width=True, hide_index=True)
    else: st.info("Holder owner details unavailable from RPC.")
    st.write("**RugCheck findings**")
    risks = item.get("rugcheck_risks") or []
    if risks: st.dataframe(pd.DataFrame(risks), use_container_width=True, hide_index=True)
    else: st.info("No RugCheck risk data returned; this is unknown, not a clean bill of health.")
    if item.get("url"): st.markdown(f'[Open DEX Screener pair]({item["url"]})')
    st.json(item)

st.divider()
st.subheader("Read-only wallet watchlist")
st.info("Configure SMART_MONEY_WALLETS in Render as comma-separated public wallet addresses. Matches show only that a configured wallet is among the largest holders; they do NOT establish profitability or smart-money skill.")
st.caption("Never enter a seed phrase or private key. No wallet connection, signing, swaps, buys or sells are implemented.")
