import os, json
import pandas as pd
import streamlit as st
from scanner import load_db

st.set_page_config(page_title="AI-connect Meme Trader V6.4", layout="wide")
st.title("🚀 AI-connect Meme Trader V6.4")
st.caption("Read-only Solana intelligence • owner-account classification • Pump.fun curve/graduation checks • liquidity diagnostics • no trading/signing")

def read_status():
    path=os.path.join(os.path.dirname(__file__),"data","scanner_status.json")
    try:
        with open(path,"r",encoding="utf-8") as f: return json.load(f)
    except Exception: return {}

status=read_status()
a,b,c=st.columns(3)
a.metric("PumpPortal",status.get("pumpportal","not confirmed"))
b.metric("Scanner",status.get("scanner","not confirmed"))
c.metric("Watched wallets",status.get("watched_wallet_count",0))
if status.get("last_error"): st.warning("Latest scanner error: "+str(status["last_error"]))
if status.get("heartbeat_at"): st.caption("Last scanner heartbeat (UTC): "+str(status["heartbeat_at"]))
if status.get("last_token_at"): st.caption("Last enriched token (UTC): "+str(status["last_token_at"]))
if st.button("Refresh dashboard"): st.rerun()
minimum=st.slider("Minimum score",0,100,0)
data=list(load_db().values())
data=[x for x in data if (x.get("scoring") or {}).get("total",0)>=minimum]
data.sort(key=lambda x:(x.get("scoring") or {}).get("total",0),reverse=True)
if not data: st.warning("No token records yet. Confirm scanner status and refresh.")
else:
    rows=[{"Score":(x.get("scoring") or {}).get("total",0),"Decision":(x.get("scoring") or {}).get("decision"),"DEX":x.get("dex_status"),"Token":x.get("base_name"),"Symbol":x.get("symbol"),"Liquidity $":x.get("liquidity_usd"),"Volume 1h $":x.get("volume_h1"),"Top 10 identified owners %":x.get("top10_pct"),"Holder status":x.get("holder_data_status"),"Curve":x.get("bonding_curve_status"),"Liquidity status":x.get("liquidity_status"),"Mint":x.get("mint")} for x in data]
    st.dataframe(pd.DataFrame(rows),use_container_width=True,hide_index=True)
    selected=st.selectbox("Inspect token",[x.get("mint") for x in data if x.get("mint")])
    item=next(x for x in data if x.get("mint")==selected)
    st.subheader(f'{item.get("base_name","Unknown")} ({item.get("symbol","—")})')
    x,y,z=st.columns(3)
    x.metric("Heuristic score",(item.get("scoring") or {}).get("total",0))
    y.metric("DEX status",item.get("dex_status","unknown"))
    z.metric("Top-10 identified-owner estimate",f'{item.get("top10_pct")}% ' if item.get("top10_pct") is not None else "Unknown")
    if item.get("raw_top10_pct") is not None:
        st.write({"Raw top-10 identified-owner estimate %":item.get("raw_top10_pct"),"After excluding exact DEX-pair address matches %":item.get("top10_ex_pair_linked_pct"),"Direct pair-address matches":item.get("pair_linked_accounts") or []})
    st.caption(f'Holder sample: {item.get("holder_accounts_checked",0)} / {item.get("holder_accounts_expected",0)} largest token accounts checked. This is not a complete holder census or beneficial-owner analysis.')
    if item.get("pair_linked_accounts"):
        st.warning("Some sampled holder accounts directly match the DEX pair address. This does not identify every pool vault or protocol-controlled account.")
    st.write("**Pump.fun curve and graduation diagnostics**")
    st.json({"Pump.fun API status":item.get("pumpfun_api_status"),"Bonding curve status":item.get("bonding_curve_status"),"Graduation status":item.get("graduation_status"),"Reported Pump.fun pool":item.get("pumpfun_pool_address"),"DEX pair matches Pump.fun pool":item.get("pumpfun_pool_pair_match"),"API error":item.get("pumpfun_api_error")})
    st.caption("Pump.fun API metadata is best-effort and may be unavailable or stale. Unknown is not treated as graduated or safe.")
    st.write("**Liquidity validation**")
    st.json({"DEX liquidity status":item.get("liquidity_status"),"USD liquidity reported":item.get("liquidity_usd"),"Base liquidity":item.get("liquidity_base"),"Quote liquidity":item.get("liquidity_quote"),"Pair labels":item.get("pair_labels")})
    st.caption("DEX liquidity is provider-reported and does not guarantee executable depth or that a swap can complete.")
    if item.get("dex_status")!="verified_pair": st.info("Token saved, but DEX Screener has not verified a Solana pair. Market metrics are pending.")
    if item.get("liquidity_usd") is not None and float(item.get("liquidity_usd") or 0)<=0: st.error("DEX reports zero USD liquidity. A verified pair does not guarantee usable liquidity.")
    if item.get("pair_timestamp_status")=="future_or_invalid": st.error("DEX pair creation timestamp is future/invalid. Token age is not trusted.")
    st.write("**Guardian diagnostics**")
    for issue in item.get("guardian_diagnostics",[]): st.write("• "+issue)
    st.write("**Scoring flags**")
    for flag in (item.get("scoring") or {}).get("flags",[]): st.write("• "+flag)
    st.write("**Authority check**")
    st.json({"mint_authority_active":item.get("mint_authority"),"freeze_authority_active":item.get("freeze_authority"),"authority_error":item.get("authority_error")})
    st.caption("True = active authority; False = revoked; Unknown = RPC could not verify.")
    st.write("**Largest identified owners (estimate)**")
    holders=item.get("top_holders") or []
    if holders: st.dataframe(pd.DataFrame(holders),use_container_width=True,hide_index=True)
    else: st.info("Holder owner details unavailable. Error: "+str(item.get("holder_error","unknown")))
    st.write("**RugCheck findings**")
    risks=item.get("rugcheck_risks") or []
    if risks: st.dataframe(pd.DataFrame(risks),use_container_width=True,hide_index=True)
    else: st.info("No RugCheck risks returned or data unavailable; this is not proof of safety. Status: "+str(item.get("rugcheck_status")))
    if item.get("url"): st.markdown(f'[Open DEX Screener pair]({item["url"]})')
    st.json(item)
st.divider()
st.subheader("Read-only wallet watchlist")
st.info("Optional Render variable SMART_MONEY_WALLETS: comma-separated public wallet addresses. A match only means the wallet appears among identified largest owners; it does not prove profitability or skill.")
st.caption("No private keys, wallet signing, swaps, buys or sells. Pool/vault and beneficial-owner identification remains incomplete.")
