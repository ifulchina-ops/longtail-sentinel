"""DexScreener public API client — DEX liquidity signals for Solana mints.

Endpoint used (free, no key required):
  GET https://api.dexscreener.com/latest/dex/tokens/{mint}

Returns, per mint, aggregated Solana-pair signals: total USD liquidity,
best-pair 24h volume, pair count, and the age of the oldest pair. These
are the liquidity-depth signals the risk model consumes.

Calls are paced and retried with backoff: public endpoints behind shared
egress IPs see transient connection cuts and throttling, so a single
failed attempt must never be mistaken for "no liquidity". If the stdlib
HTTP stack still cannot get through (some proxies cut large HTTP/1.1
responses), the client falls back to curl when available — same URL,
same parsing, just a different transport.
"""

import json
import shutil
import subprocess
import time
import urllib.request
import urllib.error

BASE = "https://api.dexscreener.com/latest/dex/tokens"
USER_AGENT = "LongTailSentinel/1.0 (+https://github.com/ifulchina-ops/longtail-sentinel)"

_last_call_at = 0.0
_PACING_SECONDS = 0.35


def _fetch(mint, retries=4):
    url = f"{BASE}/{mint}"
    last_err = None
    for attempt in range(retries):
        global _last_call_at
        wait = _PACING_SECONDS - (time.time() - _last_call_at)
        if wait > 0:
            time.sleep(wait)
        _last_call_at = time.time()
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        })
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = e
            time.sleep(min(2 * (2 ** attempt), 16))
        except Exception as e:
            last_err = e
            time.sleep(min(1.5 * (2 ** attempt), 8))

    # Transport fallback: some networks cut large stdlib-HTTP responses
    # while curl (HTTP/2) passes. Same request, different stack.
    curl = shutil.which("curl")
    if curl:
        try:
            proc = subprocess.run(
                [curl, "-s", "-m", "20", "-A", USER_AGENT, url],
                capture_output=True, text=True, timeout=30,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return json.loads(proc.stdout)
            last_err = RuntimeError(f"curl exit {proc.returncode}")
        except Exception as e:
            last_err = e
    raise RuntimeError(f"DexScreener fetch failed for {mint}: {last_err}")


def _aggregate(pairs, now_ms):
    if not pairs:
        return {"pair_count": 0, "total_liquidity_usd": 0.0, "best_volume_h24_usd": 0.0,
                "oldest_pair_age_days": None, "best_pair_url": None}
    total_liq = 0.0
    best_vol = 0.0
    best_url = None
    oldest_ms = None
    for p in pairs:
        liq = (p.get("liquidity") or {}).get("usd") or 0.0
        total_liq += float(liq)
        vol = (p.get("volume") or {}).get("h24") or 0.0
        if float(vol) > best_vol:
            best_vol = float(vol)
            best_url = p.get("url")
        created = p.get("pairCreatedAt")
        if created:
            age_ms = now_ms - int(created)
            if oldest_ms is None or age_ms > oldest_ms:
                oldest_ms = age_ms
    return {
        "pair_count": len(pairs),
        "total_liquidity_usd": round(total_liq, 2),
        "best_volume_h24_usd": round(best_vol, 2),
        "oldest_pair_age_days": round(oldest_ms / 86_400_000, 1) if oldest_ms is not None else None,
        "best_pair_url": best_url,
    }


def liquidity_signals(mint):
    """Liquidity signals for one mint.

    Returns None only if the API could not be reached after retries;
    pair_count 0 is a real signal (the token has no Solana DEX pairs).
    """
    try:
        data = _fetch(mint)
    except RuntimeError:
        return None
    pairs = [p for p in (data.get("pairs") or []) if p.get("chainId") == "solana"]
    return _aggregate(pairs, int(time.time() * 1000))


def liquidity_signals_batch(mints):
    """Liquidity signals for many mints: {mint: signals}.

    Fetched one mint at a time (paced); a mint missing from the result
    means its fetch failed after retries.
    """
    out = {}
    for mint in mints:
        sig = liquidity_signals(mint)
        if sig is not None:
            out[mint] = sig
    return out
