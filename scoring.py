"""Transparent risk scoring for long-tail Solana tokens.

Score is 0-100, HIGHER = RISKIER. Six components, each documented here and
in the README so anyone can reproduce a score from the raw inputs:

  1. Holder concentration  (0-30)  top-10 token accounts' share of supply.
       Convex curve: 30 * (share/100)^1.5 — 30% -> ~5 pts, 50% -> ~11,
       70% -> ~18, 90% -> ~26, 100% -> 30. Convex because LP vaults and
       bridge accounts inflate raw top-10 share for nearly every token;
       a linear curve saturates and stops discriminating exactly where
       real differences live (the 70-100% band).
  2. DEX liquidity         (0-25)  total USD liquidity across Solana pairs.
       >=$500k -> 0, $100k -> ~8, $25k -> ~16, <=$5k -> 25 (log scale).
  3. Mint authority        (0/10)  +10 if the mint authority is still active
       (supply can be inflated by the authority holder).
  4. Freeze authority      (0/10)  +10 if the freeze authority is still
       active (holder accounts can be frozen).
  5. Volume / market cap   (0-10)  24h volume relative to market cap.
       ratio >= 0.20 -> 0 pts, ratio <= 0.01 -> 10 pts (linear between).
  6. Token age             (0-10)  age of the oldest DEX pair.
       >=180 days -> 0 pts, <=7 days -> 10 pts (linear between).
  7. Market-cap size       (0-5)   smaller = riskier.
       >=$10M -> 0 pts, <=$250k -> 5 pts (linear between).

Labels:  <25 LOW · 25-49 MODERATE · 50-74 HIGH · >=75 EXTREME

Missing inputs score the WORST case for that component (an unverifiable
token is treated as risky, never given the benefit of the doubt), and the
breakdown records which components were defaulted.
"""

import math


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _concentration_points(top10_pct):
    if top10_pct is None:
        return 30.0, True
    return _clamp(30.0 * (top10_pct / 100.0) ** 1.5, 0, 30), False


def _liquidity_points(liq_usd):
    if liq_usd is None:
        return 25.0, True
    if liq_usd <= 5_000:
        return 25.0, False
    if liq_usd >= 500_000:
        return 0.0, False
    # log scale between $5k (25 pts) and $500k (0 pts)
    frac = (math.log10(liq_usd) - math.log10(5_000)) / (math.log10(500_000) - math.log10(5_000))
    return _clamp(25.0 * (1 - frac), 0, 25), False


def _volume_ratio_points(volume_24h, market_cap):
    if not volume_24h or not market_cap:
        return 10.0, True
    ratio = volume_24h / market_cap
    if ratio >= 0.20:
        return 0.0, False
    if ratio <= 0.01:
        return 10.0, False
    return _clamp(10.0 * (0.20 - ratio) / 0.19, 0, 10), False


def _age_points(age_days):
    if age_days is None:
        return 10.0, True
    if age_days >= 180:
        return 0.0, False
    if age_days <= 7:
        return 10.0, False
    return _clamp(10.0 * (180 - age_days) / 173.0, 0, 10), False


def _mcap_points(market_cap):
    if not market_cap:
        return 5.0, True
    if market_cap >= 10_000_000:
        return 0.0, False
    if market_cap <= 250_000:
        return 5.0, False
    return _clamp(5.0 * (10_000_000 - market_cap) / 9_750_000, 0, 5), False


def label_for(score):
    if score < 25:
        return "LOW"
    if score < 50:
        return "MODERATE"
    if score < 75:
        return "HIGH"
    return "EXTREME"


def score_token(onchain, liquidity, market):
    """Score one token.

    onchain:   dict from solana_rpc (mint_info + concentration) or {}
    liquidity: dict from dexscreener.liquidity_signals or {}
    market:    CoinGecko market dict (market_cap, total_volume, ...)
    Returns (score:int, label:str, breakdown:dict).
    """
    conc = (onchain or {}).get("concentration") or {}
    top10 = conc.get("top10_pct")
    liq = (liquidity or {}).get("total_liquidity_usd")
    age = (liquidity or {}).get("oldest_pair_age_days")
    mcap = (market or {}).get("market_cap")
    vol = (market or {}).get("total_volume")

    parts = {}
    defaulted = []

    pts, d = _concentration_points(top10)
    parts["holder_concentration"] = round(pts, 1)
    if d: defaulted.append("holder_concentration")

    pts, d = _liquidity_points(liq)
    parts["liquidity"] = round(pts, 1)
    if d: defaulted.append("liquidity")

    mint_auth = (onchain or {}).get("mint_authority")
    # mint_authority key present and non-None => authority still active.
    # Key absent (RPC failed) => worst case.
    if onchain and "mint_authority" in onchain:
        parts["mint_authority"] = 10.0 if mint_auth else 0.0
    else:
        parts["mint_authority"] = 10.0
        defaulted.append("mint_authority")

    freeze_auth = (onchain or {}).get("freeze_authority")
    if onchain and "freeze_authority" in onchain:
        parts["freeze_authority"] = 10.0 if freeze_auth else 0.0
    else:
        parts["freeze_authority"] = 10.0
        defaulted.append("freeze_authority")

    pts, d = _volume_ratio_points(vol, mcap)
    parts["volume_ratio"] = round(pts, 1)
    if d: defaulted.append("volume_ratio")

    pts, d = _age_points(age)
    parts["token_age"] = round(pts, 1)
    if d: defaulted.append("token_age")

    pts, d = _mcap_points(mcap)
    parts["market_cap_size"] = round(pts, 1)
    if d: defaulted.append("market_cap_size")

    total = int(round(sum(parts.values())))
    total = int(_clamp(total, 0, 100))
    breakdown = {"components": parts, "defaulted_components": defaulted}
    return total, label_for(total), breakdown
