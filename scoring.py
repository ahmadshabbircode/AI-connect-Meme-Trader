"""Conservative transparent V6.4 heuristic. Not a prediction or investment advice."""
def score_token(token: dict) -> dict:
    security, flags = 0, []
    mint, freeze = token.get("mint_authority"), token.get("freeze_authority")
    if mint is False: security += 10
    elif mint is True: flags.append("Mint authority is active")
    else: flags.append("Mint authority not verified")
    if freeze is False: security += 10
    elif freeze is True: flags.append("Freeze authority is active")
    else: flags.append("Freeze authority not verified")
    rug=token.get("rugcheck_score")
    if isinstance(rug,(int,float)):
        security += max(0,min(5,round(5*(1-min(max(rug,0),100)/100))))
    else: flags.append("RugCheck score unavailable")
    holders=token.get("top10_pct")
    if isinstance(holders,(int,float)):
        holder_score=15 if holders < 20 else (8 if holders < 35 else 0)
        if holders >= 35: flags.append("High estimated top-10 identified-owner concentration (35%+)")
        elif holders >= 20: flags.append("Elevated estimated top-10 identified-owner concentration (20%+)")
        if token.get("pair_linked_accounts"):
            flags.append("Concentration excludes only exact DEX-pair address matches; other pool/vault accounts may remain")
    else:
        holder_score=0; flags.append("Top-holder concentration unavailable or incomplete")
    smart=min(20,max(0,int(token.get("verified_smart_money_score",0) or 0)))
    organic=min(15,max(0,int(token.get("organic_activity_score",0) or 0)))
    narrative=min(15,max(0,int(token.get("narrative_score",0) or 0)))
    graduation=min(10,max(0,int(token.get("graduation_score",0) or 0)))
    severe=bool(token.get("critical_security_failure"))
    if mint is True or freeze is True: flags.append("Active authority requires manual risk review")
    if token.get("dex_status") != "verified_pair": flags.append("DEX pair not yet verified")
    if token.get("liquidity_usd") is not None and float(token.get("liquidity_usd") or 0) <= 0:
        flags.append("DEX reports zero USD liquidity; do not assume the pair is tradable")
    if token.get("pair_timestamp_status") == "future_or_invalid": flags.append("DEX pair timestamp is future/invalid; token age is untrusted")
    if token.get("liquidity_status") == "missing": flags.append("DEX liquidity field missing; liquidity is unverified")
    if token.get("bonding_curve_status") == "active_bonding_curve_reported": flags.append("Pump.fun API reports active bonding curve; verify on-chain")
    elif token.get("bonding_curve_status") == "unknown": flags.append("Pump.fun bonding-curve status unknown")
    if token.get("graduation_status") == "graduated_reported": flags.append("Pump.fun API reports graduation; migrated pool still needs liquidity verification")
    total=security+smart+holder_score+organic+narrative+graduation
    decision="BLOCK" if severe else ("REVIEW" if total>=65 else "LOW CONFIDENCE")
    return {"total":0 if severe else min(100,total),"components":{"security":security,"smart_money":smart,"holders":holder_score,"organic_activity":organic,"narrative":narrative,"graduation":graduation},"flags":flags+( ["RugCheck critical/danger risk reported"] if severe else [] ),"decision":decision}
