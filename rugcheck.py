"""RugCheck public API client — holder-concentration fallback.

Primary concentration data comes from Solana RPC
(getTokenLargestAccounts). Public RPC endpoints rate-limit that method
hard, and some networks block it outright; when the RPC path is
unavailable the agent falls back to RugCheck's public token report:

  GET https://api.rugcheck.xyz/v1/tokens/{mint}/report

Only the topHolders distribution is consumed here. Authorities and
supply always come from direct RPC reads (ground truth); RugCheck is a
secondary source for the one metric public RPCs throttle most.
"""

import json
import time
import urllib.request
import urllib.error

BASE = "https://api.rugcheck.xyz/v1/tokens"
USER_AGENT = "LongTailSentinel/1.0 (+https://github.com/ifulchina-ops/longtail-sentinel)"


def holder_concentration(mint, retries=3):
    """Top-holder concentration from RugCheck's report, or None.

    Returns the same shape as solana_rpc.holder_concentration:
    {accounts_seen, top1_pct, top10_pct}.
    """
    url = f"{BASE}/{mint}/report"
    last_err = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        })
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            holders = data.get("topHolders") or []
            pcts = sorted((float(h.get("pct") or 0) for h in holders), reverse=True)
            if not pcts:
                return None
            # RugCheck percentages can sum past 100 for some tokens
            # (supply-basis differences); a share cannot exceed 100%.
            return {
                "accounts_seen": len(pcts),
                "top1_pct": round(min(pcts[0], 100.0), 2),
                "top10_pct": round(min(sum(pcts[:10]), 100.0), 2),
            }
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 404:  # token unknown to RugCheck
                return None
            time.sleep(min(2 * (2 ** attempt), 8))
        except Exception as e:
            last_err = e
            time.sleep(min(1.5 * (2 ** attempt), 6))
    return None
