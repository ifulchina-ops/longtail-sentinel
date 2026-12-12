"""CoinGecko API client for LongTail Sentinel.

Uses the public CoinGecko API v3. Works without a key (public rate limits),
and automatically uses an API key when COINGECKO_API_KEY is set in the
environment:

  - Demo / Analyst keys (start with "CG-")  -> x-cg-demo-api-key header
  - Pro keys                                -> x-cg-pro-api-key header
    (force with COINGECKO_API_KEY_TYPE=pro)

Endpoints used:
  GET /search/trending                      trending coins right now
  GET /coins/markets?category=solana-ecosystem   Solana-ecosystem market data
  GET /coins/{id}                           platform mint addresses
  GET /simple/price                         spot prices for ledger marking
"""

import json
import os
import time
import urllib.request
import urllib.error

BASE = "https://api.coingecko.com/api/v3"
USER_AGENT = "LongTailSentinel/1.0 (+https://github.com/ifulchina-ops/longtail-sentinel)"


class CoinGeckoError(RuntimeError):
    pass


def _headers():
    h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    key = os.environ.get("COINGECKO_API_KEY", "").strip()
    if key:
        key_type = os.environ.get("COINGECKO_API_KEY_TYPE", "").strip().lower()
        if key_type == "pro":
            h["x-cg-pro-api-key"] = key
        else:
            # Demo and hackathon Analyst keys use the demo header.
            h["x-cg-demo-api-key"] = key
    return h


def _get(path, params=None, retries=3):
    url = BASE + path
    if params:
        qs = "&".join(f"{k}={urllib.request.quote(str(v), safe=',')}" for k, v in params.items())
        url = f"{url}?{qs}"
    last_err = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=_headers())
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 429:  # rate limited: back off and retry
                time.sleep(5 * (attempt + 1))
                continue
            raise CoinGeckoError(f"CoinGecko HTTP {e.code} for {path}") from e
        except Exception as e:  # network hiccup
            last_err = e
            time.sleep(2 * (attempt + 1))
    raise CoinGeckoError(f"CoinGecko request failed for {path}: {last_err}")


def trending_coin_ids():
    """Return the ids of coins trending on CoinGecko right now."""
    data = _get("/search/trending")
    return [c["item"]["id"] for c in data.get("coins", [])]


def solana_ecosystem_markets(per_page=250, page=1):
    """Market data for the Solana-ecosystem category, largest first."""
    return _get("/coins/markets", {
        "vs_currency": "usd",
        "category": "solana-ecosystem",
        "order": "market_cap_desc",
        "per_page": per_page,
        "page": page,
        "sparkline": "false",
        "price_change_percentage": "24h,7d",
    })


def markets_by_ids(ids):
    """Market data for specific coin ids (used to enrich trending coins)."""
    if not ids:
        return []
    return _get("/coins/markets", {
        "vs_currency": "usd",
        "ids": ",".join(ids),
        "order": "market_cap_desc",
        "per_page": 250,
        "page": 1,
        "sparkline": "false",
        "price_change_percentage": "24h,7d",
    })


def solana_mint(coin_id):
    """Return the Solana mint address for a CoinGecko coin id, or None."""
    data = _get(f"/coins/{coin_id}", {
        "localization": "false",
        "tickers": "false",
        "market_data": "false",
        "community_data": "false",
        "developer_data": "false",
    })
    platforms = data.get("platforms") or {}
    mint = platforms.get("solana")
    return mint or None


def simple_prices(ids):
    """Spot USD prices for coin ids: {id: price}."""
    if not ids:
        return {}
    data = _get("/simple/price", {"ids": ",".join(ids), "vs_currencies": "usd"})
    return {cid: v.get("usd") for cid, v in data.items()}
