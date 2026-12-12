#!/usr/bin/env python3
"""LongTail Sentinel — main agent loop.

One run:
  1. Discover candidates: CoinGecko trending coins + Solana-ecosystem
     market list, filtered to the long tail (market cap $50k-$25M,
     24h volume >= $10k). Trending coins that pass the filter are
     prioritized ("new/hot" signal); the final watchlist keeps the
     candidates with the deepest real Solana DEX liquidity.
  2. Resolve each candidate's Solana mint via CoinGecko (cached).
  3. Verify on-chain via Solana RPC: mint/freeze authorities, supply,
     largest-account holder concentration.
  4. Pull DEX liquidity signals from DexScreener.
  5. Score risk (see scoring.py — fully documented formula).
  6. Update the paper-trade ledger (see ledger.py).
  7. Write data/watchlist.json and render dashboard/index.html.

Usage:
  python3 sentinel.py run         full cycle (default)
  python3 sentinel.py dashboard   re-render dashboard from existing data

Environment:
  COINGECKO_API_KEY        optional CoinGecko key (Demo/Analyst/Pro)
  COINGECKO_API_KEY_TYPE   set to "pro" for Pro keys
  SOLANA_RPC_URL           optional RPC override
"""

import json
import os
import sys
import time
from datetime import datetime, timezone

import coingecko
import solana_rpc
import dexscreener
import rugcheck
import scoring
import ledger as ledger_mod
import dashboard as dashboard_mod

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "data")
MINT_CACHE_PATH = os.path.join(DATA_DIR, "mint_cache.json")
WATCHLIST_PATH = os.path.join(DATA_DIR, "watchlist.json")

# Long-tail filter
MIN_MARKET_CAP = 50_000
MAX_MARKET_CAP = 25_000_000
MIN_VOLUME_24H = 10_000
MAX_CANDIDATES = 12       # final watchlist size (keeps RPC usage polite)
MINT_RESOLVE_POOL = 24    # resolve mints for this many, then keep the most liquid


def _load_mint_cache():
    if os.path.exists(MINT_CACHE_PATH):
        with open(MINT_CACHE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save_mint_cache(cache):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(MINT_CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2)


def _is_long_tail(m):
    mcap = m.get("market_cap") or 0
    vol = m.get("total_volume") or 0
    return MIN_MARKET_CAP <= mcap <= MAX_MARKET_CAP and vol >= MIN_VOLUME_24H


def discover_candidates():
    """Return market dicts for long-tail Solana candidates."""
    print("[1/5] Discovering candidates from CoinGecko (trending + Solana ecosystem)...")
    trending_ids = set()
    try:
        trending_ids = set(coingecko.trending_coin_ids())
        print(f"      trending coins: {len(trending_ids)}")
    except coingecko.CoinGeckoError as e:
        print(f"      trending fetch failed ({e}); continuing with ecosystem list")

    ecosystem = coingecko.solana_ecosystem_markets(per_page=250, page=1)
    try:
        ecosystem += coingecko.solana_ecosystem_markets(per_page=250, page=2)
    except coingecko.CoinGeckoError as e:
        print(f"      ecosystem page 2 failed ({e}); using page 1 only")
    print(f"      solana-ecosystem markets: {len(ecosystem)}")

    by_id = {m["id"]: m for m in ecosystem}
    # Enrich trending coins that are not in the ecosystem page (e.g. new listings).
    missing_trending = [cid for cid in trending_ids if cid not in by_id]
    if missing_trending:
        try:
            for m in coingecko.markets_by_ids(missing_trending):
                by_id[m["id"]] = m
        except coingecko.CoinGeckoError as e:
            print(f"      trending enrichment failed ({e})")

    candidates = []
    for m in by_id.values():
        if not _is_long_tail(m):
            continue
        m = dict(m)
        m["_source"] = "trending" if m["id"] in trending_ids else "solana-ecosystem"
        candidates.append(m)

    # Trending first, then by 24h volume.
    candidates.sort(key=lambda m: (0 if m["_source"] == "trending" else 1, -(m.get("total_volume") or 0)))
    print(f"      long-tail candidates after filter: {len(candidates)}")
    return candidates


def resolve_mints(candidates):
    """Attach Solana mints (cached); keep the most liquid MAX_CANDIDATES.

    A token can sit in CoinGecko's Solana-ecosystem category while its real
    market is elsewhere (CEX-only, or another chain). The watchlist is for
    tokens that actually trade on Solana DEXs, so after mint resolution we
    rank the pool by real Solana DEX liquidity and keep the top
    MAX_CANDIDATES. Trending candidates win ties.
    """
    print("[2/5] Resolving Solana mints via CoinGecko...")
    cache = _load_mint_cache()
    resolved = []
    for m in candidates:
        cid = m["id"]
        if cid in cache:
            mint = cache[cid]
        else:
            try:
                mint = coingecko.solana_mint(cid)
            except coingecko.CoinGeckoError as e:
                print(f"      mint lookup failed for {cid} ({e})")
                mint = None
            cache[cid] = mint
            time.sleep(1.2)  # stay polite on the public tier
        if mint:
            m = dict(m)
            m["_mint"] = mint
            resolved.append(m)
        if len(resolved) >= MINT_RESOLVE_POOL:
            break
    _save_mint_cache(cache)
    print(f"      candidates with Solana mint: {len(resolved)}; ranking by DEX liquidity...")

    liq_by_mint = dexscreener.liquidity_signals_batch([m["_mint"] for m in resolved])
    for m in resolved:
        m["_liquidity"] = liq_by_mint.get(m["_mint"]) or {}
    resolved.sort(key=lambda m: (
        0 if m.get("_source") == "trending" else 1,
        -(m["_liquidity"].get("total_liquidity_usd") or 0),
    ))
    final = resolved[:MAX_CANDIDATES]
    print(f"      final watchlist pool: {len(final)}")
    return final


def analyze(m):
    """Run on-chain + liquidity checks and score one candidate.

    Each RPC call is attempted independently: a throttled
    getTokenLargestAccounts must not discard authority data that already
    arrived, and supply falls back to the mint account's own fields.
    """
    mint = m["_mint"]
    onchain = {}
    try:
        info = solana_rpc.mint_info(mint)
        if info:
            onchain.update(info)
    except solana_rpc.SolanaRPCError as e:
        print(f"      mint_info failed for {m['symbol']} ({e})")
    supply = None
    try:
        supply = solana_rpc.token_supply(mint)
    except solana_rpc.SolanaRPCError as e:
        print(f"      token_supply failed for {m['symbol']} ({e})")
    if supply is None and onchain.get("supply_raw") is not None and onchain.get("decimals") is not None:
        supply = int(onchain["supply_raw"]) / (10 ** int(onchain["decimals"]))
    onchain["supply_ui"] = supply
    conc = None
    try:
        conc = solana_rpc.holder_concentration(mint, supply)
        if conc:
            onchain["concentration_source"] = "rpc:getTokenLargestAccounts"
    except solana_rpc.SolanaRPCError as e:
        print(f"      RPC holder_concentration failed for {m['symbol']} ({e})")
    if not conc:
        # Public RPCs throttle getTokenLargestAccounts hard; fall back to
        # RugCheck's holder distribution rather than scoring blind.
        conc = rugcheck.holder_concentration(mint)
        if conc:
            onchain["concentration_source"] = "rugcheck:topHolders"
            print(f"      concentration via RugCheck fallback for {m['symbol']}")
    if conc:
        onchain["concentration"] = conc
    else:
        print(f"      no concentration data for {m['symbol']}; scoring worst-case")
    liq = m.get("_liquidity")
    if liq is None:
        liq = dexscreener.liquidity_signals(mint) or {}
    score, label, breakdown = scoring.score_token(onchain, liq, m)
    return {
        "coin_id": m["id"],
        "symbol": m.get("symbol"),
        "name": m.get("name"),
        "mint": mint,
        "source": m.get("_source"),
        "price_usd": m.get("current_price"),
        "price_change_24h_pct": m.get("price_change_percentage_24h"),
        "market_cap_usd": m.get("market_cap"),
        "volume_24h_usd": m.get("total_volume"),
        "liquidity_usd": liq.get("total_liquidity_usd"),
        "pair_count": liq.get("pair_count"),
        "pair_age_days": liq.get("oldest_pair_age_days"),
        "dex_url": liq.get("best_pair_url"),
        "onchain": onchain,
        "risk_score": score,
        "risk_label": label,
        "score_breakdown": breakdown,
        "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def run():
    candidates = discover_candidates()
    candidates = resolve_mints(candidates)
    if not candidates:
        print("No candidates with a Solana mint this run. Nothing to score.")
        return 1

    print("[3/5] On-chain verification + liquidity + risk scoring...")
    watchlist = []
    for m in candidates:
        t = analyze(m)
        watchlist.append(t)
        conc = (t["onchain"].get("concentration") or {}).get("top10_pct")
        print(f"      {t['symbol'].upper():<10} score={t['risk_score']:>3} {t['risk_label']:<8} "
              f"liq=${(t['liquidity_usd'] or 0):,.0f} top10={conc}% mcap=${(t['market_cap_usd'] or 0):,.0f}")
    watchlist.sort(key=lambda t: t["risk_score"])

    print("[4/5] Updating paper-trade ledger...")
    led = ledger_mod.load()
    opened, closed = ledger_mod.update(led, watchlist)
    ledger_mod.save(led)
    summ = ledger_mod.summary(led, watchlist)
    print(f"      opened={opened} closed={closed} open={summ['open_trades']} "
          f"realized=${summ['realized_pnl_usd']} unrealized=${summ['unrealized_pnl_usd']}")

    os.makedirs(DATA_DIR, exist_ok=True)
    with open(WATCHLIST_PATH, "w", encoding="utf-8") as f:
        json.dump(watchlist, f, indent=2)

    print("[5/5] Rendering dashboard...")
    out = dashboard_mod.render(watchlist, led, summ)
    print(f"      dashboard: {out}")
    print("Run complete.")
    return 0


def render_only():
    with open(WATCHLIST_PATH, "r", encoding="utf-8") as f:
        watchlist = json.load(f)
    led = ledger_mod.load()
    summ = ledger_mod.summary(led, watchlist)
    out = dashboard_mod.render(watchlist, led, summ)
    print(f"Dashboard re-rendered: {out}")
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        sys.exit(run())
    elif cmd == "dashboard":
        sys.exit(render_only())
    else:
        print(__doc__)
        sys.exit(2)
