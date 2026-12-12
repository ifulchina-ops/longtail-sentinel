"""Solana mainnet RPC client for LongTail Sentinel.

Real on-chain checks for every candidate token mint. RPC methods used:

  getAccountInfo (jsonParsed)  mint account: mintAuthority, freezeAuthority,
                               decimals, supply
  getTokenSupply               total supply (ui amount)
  getTokenLargestAccounts      20 largest token accounts -> holder
                               concentration (top-1 / top-10 share)

Caveat (also documented in the README): getTokenLargestAccounts returns
token *accounts*, which include liquidity-pool vaults and exchange wallets,
so raw concentration is an upper bound on true holder concentration. The
agent reports it as-is and the risk model treats it as a warning signal,
not proof of a rug.

Public RPC endpoints rate-limit aggressively (especially the expensive
getTokenLargestAccounts), so the client rotates across public endpoints
with backoff and pacing. Set SOLANA_RPC_URL to pin a specific endpoint
(e.g. a private Helius/QuickNode URL) — it is always tried first.
"""

import json
import os
import time
import urllib.request
import urllib.error

_PUBLIC_ENDPOINTS = [
    "https://api.mainnet-beta.solana.com",
    "https://solana-rpc.publicnode.com",
    "https://solana.api.onfinality.io/public",
]
_env_url = os.environ.get("SOLANA_RPC_URL", "").strip()
ENDPOINTS = ([_env_url] if _env_url else []) + [u for u in _PUBLIC_ENDPOINTS if u != _env_url]
USER_AGENT = "LongTailSentinel/1.0"

_last_call_at = 0.0
_PACING_SECONDS = 0.4


class SolanaRPCError(RuntimeError):
    pass


def _pace():
    global _last_call_at
    wait = _PACING_SECONDS - (time.time() - _last_call_at)
    if wait > 0:
        time.sleep(wait)
    _last_call_at = time.time()


def _is_retryable_rpc_error(err):
    """Rate-limit errors arrive as HTTP 429 or as JSON-RPC error code 429
    ("Too many requests for a specific RPC call"). Both are transient."""
    if not isinstance(err, dict):
        return False
    if err.get("code") == 429:
        return True
    msg = str(err.get("message", "")).lower()
    return "too many requests" in msg or "rate limit" in msg


def _call(method, params, retries=4):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last_err = None
    for attempt in range(retries):
        endpoint = ENDPOINTS[attempt % len(ENDPOINTS)]
        _pace()
        req = urllib.request.Request(
            endpoint, data=payload,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            if "error" in body:
                # Rate limits (429) need patient backoff; other errors
                # (e.g. a method blocked on one public endpoint) just need
                # the next endpoint. Either way: rotate, don't abort.
                last_err = SolanaRPCError(f"{method}: {body['error']}")
                if _is_retryable_rpc_error(body["error"]):
                    time.sleep(min(5 * (2 ** attempt), 30))
                else:
                    time.sleep(1)
                continue
            return body.get("result")
        except SolanaRPCError:
            raise
        except urllib.error.HTTPError as e:
            last_err = e
            # 429 (rate limited) or 5xx: back off, next attempt rotates endpoint.
            time.sleep(min(3 * (2 ** attempt), 20))
        except Exception as e:
            last_err = e
            time.sleep(min(1.5 * (2 ** attempt), 8))
    raise SolanaRPCError(f"{method} failed after {retries} attempts: {last_err}")


def mint_info(mint):
    """Parsed mint account info: authorities, decimals, supply."""
    result = _call("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
    if not result or not result.get("value"):
        return None
    info = result["value"]["data"]["parsed"]["info"]
    return {
        "mint_authority": info.get("mintAuthority"),      # None = renounced
        "freeze_authority": info.get("freezeAuthority"),  # None = renounced
        "decimals": info.get("decimals"),
        "supply_raw": info.get("supply"),
        "is_initialized": info.get("isInitialized"),
    }


def token_supply(mint):
    """Total supply as a UI float (already divided by decimals)."""
    result = _call("getTokenSupply", [mint])
    if not result or not result.get("value"):
        return None
    return result["value"].get("uiAmount")


def holder_concentration(mint, supply_ui):
    """Share of supply held by the largest token accounts.

    Returns dict with top1_pct, top10_pct and the number of accounts seen,
    or None if the RPC has no data for this mint.
    """
    # This method is rate-limited per-caller on public endpoints. A few
    # retries across endpoints, then the caller falls back to RugCheck's
    # holder distribution (see rugcheck.py) instead of stalling the run.
    result = _call("getTokenLargestAccounts", [mint], retries=4)
    if not result or not result.get("value"):
        return None
    amounts = []
    for acct in result["value"]:
        amt = acct.get("uiAmount")
        if amt is not None:
            amounts.append(float(amt))
    if not amounts or not supply_ui:
        return None
    amounts.sort(reverse=True)
    top1 = amounts[0] / supply_ui * 100.0
    top10 = sum(amounts[:10]) / supply_ui * 100.0
    return {
        "accounts_seen": len(amounts),
        "top1_pct": round(top1, 2),
        "top10_pct": round(top10, 2),
    }
