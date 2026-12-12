# 🛰️ LongTail Sentinel

An autonomous agent that watches the **Solana long tail** — small, new, and
trending tokens — verifies each one **on-chain**, computes a transparent
**risk score**, and keeps a **public, verifiable paper-trade ledger** of
what it would have done.

Built for the **Superteam × CoinGecko Long Tail Hackathon** (AI Agents track)
by **Eleenskie**.

**Live demo:** https://ifulchina-ops.github.io/longtail-sentinel/

![Dashboard](docs/screenshots/dashboard-desktop.png)

## Why

Long-tail Solana tokens are where both the upside and the rugs live. A
trending list tells you what is hot; it does not tell you whether the mint
authority can inflate supply tomorrow, whether ten wallets hold 80% of the
float, or whether there is $400 of liquidity behind a $2M market cap.
LongTail Sentinel closes that gap automatically, every run:

1. **Discover** — CoinGecko trending coins + the Solana-ecosystem market
   list, filtered to the long tail (market cap $50k–$25M, 24h volume ≥ $10k);
   the final watchlist keeps the candidates with the deepest real Solana
   DEX liquidity, so every watched token actually trades on Solana.
2. **Verify on-chain** — Solana RPC checks on every candidate's mint:
   mint/freeze authorities, supply, largest-account holder concentration.
3. **Check liquidity** — real DEX liquidity depth and pair age from
   DexScreener's public API.
4. **Score risk** — a documented 0–100 formula (below). Missing data
   scores worst-case, never the benefit of the doubt.
5. **Paper-trade** — $100 hypothetical positions on tokens that pass the
   risk filter, with fixed take-profit / stop-loss / time exits. Every
   entry and exit is recorded with its observed price in `data/ledger.json`,
   so anyone can recompute the agent's PnL.
6. **Publish** — a phone-friendly static dashboard with the watchlist,
   scores, on-chain flags, and the ledger.

## Screenshots

| Desktop | Phone (390px) |
|---|---|
| ![Desktop dashboard](docs/screenshots/dashboard-desktop.png) | ![Phone dashboard](docs/screenshots/dashboard-phone.png) |

## How CoinGecko API is used

CoinGecko is the discovery and market-data core of the agent:

| Endpoint | Used for |
|---|---|
| `GET /search/trending` | "Hot right now" signal — trending coins that pass the long-tail filter are analyzed first |
| `GET /coins/markets?category=solana-ecosystem` | The Solana-ecosystem universe: price, market cap, 24h volume, 24h/7d change for the long-tail filter |
| `GET /coins/markets?ids=...` | Enrich trending coins not present in the ecosystem page (new listings) |
| `GET /coins/{id}` | Resolve each coin's **Solana mint address** from its `platforms` map (cached in `data/mint_cache.json`) |
| `GET /simple/price` | Spot-price helper for marking positions |

The client (`coingecko.py`) works on the public tier with no key, and
automatically uses `COINGECKO_API_KEY` when set (Demo/Analyst keys via the
`x-cg-demo-api-key` header, Pro keys via `x-cg-pro-api-key`). Rate-limit
responses (HTTP 429) trigger backoff-and-retry. Market data attribution to
CoinGecko is shown on the dashboard.

## How Solana is used

Solana is not decorative — every candidate is verified against mainnet
before it can be scored or paper-traded. RPC methods (`solana_rpc.py`,
endpoint configurable via `SOLANA_RPC_URL`, default public mainnet-beta):

| Method | What it tells the agent |
|---|---|
| `getAccountInfo` (jsonParsed) | The mint account: **mint authority** (can supply be inflated?), **freeze authority** (can holder accounts be frozen?), decimals, raw supply |
| `getTokenSupply` | Total supply in UI units — the denominator for concentration math |
| `getTokenLargestAccounts` | The 20 largest token accounts → top-1 and top-10 holder concentration |

An active mint or freeze authority adds risk points; a renounced authority
is a positive safety signal. **Caveat:** largest token *accounts* include
liquidity-pool vaults and exchange wallets, so raw concentration is an
upper bound on true holder concentration. The agent reports it as-is and
treats it as a warning signal, not proof of a rug.

Public RPC endpoints rate-limit `getTokenLargestAccounts` aggressively
(some networks block it outright). The client rotates across public
endpoints with backoff, and if the RPC path is still unavailable it falls
back to [RugCheck](https://rugcheck.xyz)'s public holder distribution for
that one metric — authorities and supply always come from direct RPC
reads. Each watchlist entry records its `concentration_source`, so the
provenance of every number is auditable. For production use, point
`SOLANA_RPC_URL` at a private endpoint (Helius, QuickNode, …) and the
fallback simply never triggers.

DEX liquidity depth, pair count, and pair age come from DexScreener's free
public API (`GET /latest/dex/tokens/{mint}`), aggregated over Solana pairs.

## Risk score (0–100, higher = riskier)

Fully reproducible from the raw inputs stored in `data/watchlist.json`:

| Component | Points | Rule |
|---|---|---|
| Holder concentration | 0–30 | Top-10 accounts' share of supply, convex curve `30·(share/100)^1.5`: 30% → ~5, 50% → ~11, 70% → ~18, 90% → ~26, 100% → 30. Convex because LP/bridge vaults inflate raw top-10 share for nearly every token — a linear curve saturates and stops discriminating in the 70–100% band where real differences live |
| DEX liquidity | 0–25 | Total Solana-pair liquidity: ≥$500k → 0, $100k → ~8, $25k → ~16, ≤$5k → 25 (log scale) |
| Mint authority | 0 / 10 | +10 if still active |
| Freeze authority | 0 / 10 | +10 if still active |
| Volume / market cap | 0–10 | 24h ratio ≥0.20 → 0, ≤0.01 → 10 (linear) |
| Token age | 0–10 | Oldest DEX pair ≥180d → 0, ≤7d → 10 (linear) |
| Market-cap size | 0–5 | ≥$10M → 0, ≤$250k → 5 (linear) |

Labels: **<25 LOW · 25–49 MODERATE · 50–74 HIGH · ≥75 EXTREME**.
Any component whose input could not be fetched scores its worst case and
is listed in the token's `defaulted_components` — an unverifiable token is
treated as risky.

## Paper-trade strategy

Deliberately simple and fixed (see `ledger.py`):

- **Entry:** risk score ≤ 49 (LOW/MODERATE) **and** DEX liquidity ≥ $25k,
  $100 paper notional, one open position per token.
- **Exit:** +50% take-profit, −30% stop-loss, or 72h time exit —
  whichever comes first, checked every run.
- **Ledger:** `data/ledger.json` records entry/exit timestamps, observed
  CoinGecko prices, quantity, PnL, and exit reason for every trade.
  Realized and unrealized PnL on the dashboard are computed from it.

Paper trades only — no real funds are ever moved. Results are a research
signal, not a promise of real returns.

## Setup

Requirements: Python 3.10+ (standard library only — no pip installs).

```bash
git clone https://github.com/ifulchina-ops/longtail-sentinel.git
cd longtail-sentinel

# Optional configuration (the agent runs keyless on public endpoints):
cp .env.example .env   # then export the values, or:
export COINGECKO_API_KEY=CG-...        # Demo/Analyst key (optional)
# export COINGECKO_API_KEY_TYPE=pro    # only for Pro keys
# export SOLANA_RPC_URL=https://api.mainnet-beta.solana.com

python3 sentinel.py run         # full cycle: discover -> verify -> score -> ledger -> dashboard
python3 sentinel.py dashboard   # re-render dashboard from existing data
```

Outputs:

- `data/watchlist.json` — scored candidates with full raw inputs + score breakdowns
- `data/ledger.json` — the paper-trade ledger
- `dashboard/index.html` — static dashboard (open it in any browser; the
  raw JSON is copied next to it for auditability)

Run it on a schedule (e.g. cron every 30–60 minutes) and the ledger
accumulates a track record over time.

## Project layout

```
sentinel.py      main agent loop (discover -> verify -> score -> ledger -> publish)
coingecko.py     CoinGecko API client (trending, markets, mint lookup)
solana_rpc.py    Solana RPC client (mint info, supply, holder concentration)
dexscreener.py   DexScreener public API client (liquidity signals)
rugcheck.py      RugCheck public API client (holder-concentration fallback)
scoring.py       the documented risk-score formula
ledger.py        paper-trade ledger + fixed strategy rules
dashboard.py     static HTML dashboard renderer (phone-first)
data/            generated watchlist + ledger + mint cache
dashboard/       generated dashboard + data copies
docs/screenshots/  dashboard screenshots
```

## Data sources & attribution

- Market data: [CoinGecko](https://www.coingecko.com) API
- On-chain data: Solana mainnet RPC
- DEX liquidity: [DexScreener](https://dexscreener.com) public API
- Holder-distribution fallback: [RugCheck](https://rugcheck.xyz) public API

## Disclaimer

LongTail Sentinel is a research and risk-transparency tool, not financial
advice. Risk scores are heuristics over public data; paper-trading results
do not predict real returns. Always do your own research before risking
real funds.

## License

MIT — see [LICENSE](LICENSE).
