"""Transparent risk-aware heuristic. Not an AI prediction or investment advice."""
def score_token(token: dict) -> dict:
    security = 0
    flags = []
    if token.get("mint_authority") is False: security += 10
    elif token.get("mint_authority") is True: flags.append("Mint authority is active")
    else: flags.append("Mint authority not verified")
    if token.get("freeze_authority") is False: security += 10
    elif token.get("freeze_authority") is True: flags.append("Freeze authority is active")
    else: flags.append("Freeze authority not verified")
    rug = token.get("rugcheck_score")
    if isinstance(rug, (int, float)):
        security += max(0, min(5, round(5 * (1 - min(max(rug, 0), 100) / 100))))
    else:
        flags.append("RugCheck score unavailable")
    holders = token.get("top10_pct")
    if isinstance(holders, (int, float)):
        holder_score = 15 if holders < 20 else (8 if holders < 35 else 0)
        if holders >= 35: flags.append("High top-10 owner concentration (35%+)")
        elif holders >= 20: flags.append("Elevated top-10 owner concentration (20%+)")
    else:
        holder_score = 0
        flags.append("Top-holder concentration unavailable")
    smart = min(20, max(0, int(token.get("verified_smart_money_score", 0))))
    organic = min(15, max(0, int(token.get("organic_activity_score", 0))))
    narrative = min(15, max(0, int(token.get("narrative_score", 0))))
    graduation = min(10, max(0, int(token.get("graduation_score", 0))))
    severe = bool(token.get("critical_security_failure"))
    if token.get("mint_authority") is True or token.get("freeze_authority") is True:
        flags.append("Active authority requires manual risk review")
    total = security + smart + holder_score + organic + narrative + graduation
    decision = "BLOCK" if severe else ("REVIEW" if total >= 65 else "LOW CONFIDENCE")
    return {
        "total": 0 if severe else min(100, total),
        "components": {"security":security, "smart_money":smart, "holders":holder_score,
                       "organic_activity":organic, "narrative":narrative, "graduation":graduation},
        "flags": flags + (["RugCheck critical/danger risk reported"] if severe else []),
        "decision": decision
    }
