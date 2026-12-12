"""Render the LongTail Sentinel dashboard as a single static HTML file.

Phone-first layout: cards instead of wide tables, max-width container,
no horizontal scrolling at 390px. Output: dashboard/index.html plus a
copy of the raw data next to it (watchlist.json / ledger.json) so the
page is self-contained and auditable.
"""

import html
import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(ROOT, "dashboard")

LABEL_COLORS = {"LOW": "#2ecc71", "MODERATE": "#f1c40f", "HIGH": "#e67e22", "EXTREME": "#e74c3c"}


def _fmt_usd(x):
    if x is None:
        return "n/a"
    if abs(x) >= 1_000_000:
        return f"${x/1_000_000:.2f}M"
    if abs(x) >= 1_000:
        return f"${x/1_000:.1f}k"
    return f"${x:,.2f}"


def _fmt_price(x):
    if x is None:
        return "n/a"
    if x >= 1:
        return f"${x:,.4f}"
    if x >= 0.0001:
        return f"${x:.6f}"
    return f"${x:.8f}"


def _fmt_pct(x):
    if x is None:
        return "n/a"
    sign = "+" if x > 0 else ""
    return f"{sign}{x:.1f}%"


def _badge(label, score):
    color = LABEL_COLORS.get(label, "#95a5a6")
    return (f'<span class="badge" style="background:{color}">{html.escape(label)} · {score}</span>')


def _flag(text, bad):
    cls = "flag bad" if bad else "flag ok"
    return f'<span class="{cls}">{html.escape(text)}</span>'


def _token_card(t):
    oc = t.get("onchain") or {}
    conc = oc.get("concentration") or {}
    mint_auth = oc.get("mint_authority")
    freeze_auth = oc.get("freeze_authority")
    flags = []
    if "mint_authority" in oc:
        flags.append(_flag("Mint authority: ACTIVE" if mint_auth else "Mint authority: renounced", bool(mint_auth)))
    if "freeze_authority" in oc:
        flags.append(_flag("Freeze authority: ACTIVE" if freeze_auth else "Freeze authority: renounced", bool(freeze_auth)))
    if t.get("source"):
        flags.append(_flag(f"via {t['source']}", False))
    dex_link = ""
    if t.get("dex_url"):
        dex_link = f' · <a href="{html.escape(t["dex_url"])}" target="_blank" rel="noopener">DEX pair</a>'
    return f"""
    <article class="card">
      <div class="card-head">
        <div>
          <h3>{html.escape(t.get('name') or '')} <span class="sym">{html.escape((t.get('symbol') or '').upper())}</span></h3>
          <div class="mint">{html.escape(t.get('mint') or 'mint n/a')}</div>
        </div>
        {_badge(t.get('risk_label') or '?', t.get('risk_score'))}
      </div>
      <div class="grid">
        <div><span class="k">Price</span><span class="v">{_fmt_price(t.get('price_usd'))}</span></div>
        <div><span class="k">24h</span><span class="v">{_fmt_pct(t.get('price_change_24h_pct'))}</span></div>
        <div><span class="k">Market cap</span><span class="v">{_fmt_usd(t.get('market_cap_usd'))}</span></div>
        <div><span class="k">24h volume</span><span class="v">{_fmt_usd(t.get('volume_24h_usd'))}</span></div>
        <div><span class="k">DEX liquidity</span><span class="v">{_fmt_usd(t.get('liquidity_usd'))}</span></div>
        <div><span class="k">Top-10 holders</span><span class="v">{conc.get('top10_pct', 'n/a')}%</span></div>
        <div><span class="k">Top-1 holder</span><span class="v">{conc.get('top1_pct', 'n/a')}%</span></div>
        <div><span class="k">Pair age</span><span class="v">{t.get('pair_age_days', 'n/a')}d</span></div>
      </div>
      <div class="flags">{''.join(flags)}{dex_link}</div>
    </article>"""


def _ledger_rows(ledger, watchlist):
    by_id = {w["coin_id"]: w for w in watchlist}
    rows = []
    for t in sorted(ledger["trades"], key=lambda x: x["id"], reverse=True):
        if t["status"] == "open":
            w = by_id.get(t["coin_id"])
            price = w.get("price_usd") if w else None
            pnl = (price - t["entry_price"]) * t["quantity"] if price else None
            pnl_pct = (price / t["entry_price"] - 1) * 100 if price else None
            state = f"OPEN · now {_fmt_price(price)} · {_fmt_pct(pnl_pct)} ({_fmt_usd(pnl)})"
        else:
            state = (f"CLOSED · {html.escape(t.get('exit_reason') or '')} · "
                     f"{_fmt_pct(t.get('pnl_pct'))} ({_fmt_usd(t.get('pnl_usd'))})")
        rows.append(f"""
        <div class="trade">
          <div class="trade-head"><strong>#{t['id']} {html.escape((t.get('symbol') or '').upper())}</strong>
          <span class="trade-state">{state}</span></div>
          <div class="trade-meta">Entry {html.escape(t['entry_time'])} @ {_fmt_price(t['entry_price'])}
          · ${t['notional_usd']:.0f} paper · entry risk score {t.get('entry_risk_score')}</div>
        </div>""")
    return "".join(rows) if rows else '<p class="muted">No paper trades yet. The agent opens a position only when a token scores LOW/MODERATE with at least $25k DEX liquidity.</p>'


def render(watchlist, ledger, summary):
    os.makedirs(OUT_DIR, exist_ok=True)
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    cards = "".join(_token_card(t) for t in watchlist) or '<p class="muted">No candidates this run.</p>'
    win = f"{summary['win_rate_pct']}%" if summary.get("win_rate_pct") is not None else "n/a"
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LongTail Sentinel — Solana long-tail risk watchlist</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin:0; font-family: -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
         background:#0d1117; color:#e6edf3; line-height:1.45; }}
  .wrap {{ max-width: 860px; margin: 0 auto; padding: 20px 16px 40px; }}
  header h1 {{ font-size: 26px; margin: 4px 0 2px; }}
  .sub {{ color:#9fb0c3; font-size: 14px; margin-bottom: 6px; }}
  .attrib {{ color:#7d8ea3; font-size: 12px; }}
  h2 {{ font-size: 18px; margin: 26px 0 10px; border-bottom: 1px solid #26303c; padding-bottom: 6px; }}
  .stats {{ display:flex; flex-wrap:wrap; gap:10px; margin: 14px 0 4px; }}
  .stat {{ background:#161b22; border:1px solid #26303c; border-radius:10px; padding:10px 14px; min-width:130px; flex:1; }}
  .stat .n {{ font-size:20px; font-weight:700; }}
  .stat .l {{ font-size:11px; color:#9fb0c3; text-transform:uppercase; letter-spacing:.04em; }}
  .card {{ background:#161b22; border:1px solid #26303c; border-radius:12px; padding:14px; margin:10px 0; }}
  .card-head {{ display:flex; justify-content:space-between; align-items:flex-start; gap:10px; flex-wrap:wrap; }}
  .card h3 {{ margin:0; font-size:17px; }}
  .sym {{ color:#9fb0c3; font-size:13px; }}
  .mint {{ font-size:11px; color:#7d8ea3; word-break:break-all; margin-top:2px; }}
  .badge {{ color:#0d1117; font-weight:700; font-size:12px; padding:4px 10px; border-radius:999px; white-space:nowrap; }}
  .grid {{ display:grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap:8px 14px; margin-top:12px; }}
  .grid .k {{ display:block; font-size:11px; color:#9fb0c3; text-transform:uppercase; letter-spacing:.03em; }}
  .grid .v {{ font-size:15px; font-weight:600; }}
  .flags {{ margin-top:10px; font-size:12px; display:flex; flex-wrap:wrap; gap:6px; align-items:center; }}
  .flag {{ border:1px solid #26303c; border-radius:999px; padding:2px 8px; }}
  .flag.bad {{ color:#ff9d8a; border-color:#5c2e24; }}
  .flag.ok {{ color:#8fe3b0; border-color:#234d33; }}
  .trade {{ background:#161b22; border:1px solid #26303c; border-radius:10px; padding:10px 14px; margin:8px 0; }}
  .trade-head {{ display:flex; justify-content:space-between; gap:10px; flex-wrap:wrap; }}
  .trade-state {{ font-size:13px; color:#c9d6e3; }}
  .trade-meta {{ font-size:12px; color:#9fb0c3; margin-top:3px; }}
  .muted {{ color:#9fb0c3; }}
  a {{ color:#58a6ff; }}
  footer {{ margin-top:30px; font-size:12px; color:#7d8ea3; border-top:1px solid #26303c; padding-top:12px; }}
  code {{ background:#1c2330; padding:1px 5px; border-radius:4px; font-size:12px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>🛰️ LongTail Sentinel</h1>
    <div class="sub">An autonomous agent that scans Solana long-tail tokens, verifies them on-chain, scores their risk, and keeps a public paper-trade ledger.</div>
    <div class="attrib">Market data by <a href="https://www.coingecko.com" target="_blank" rel="noopener">CoinGecko</a> · On-chain data via Solana mainnet RPC · DEX liquidity via DexScreener · Updated {generated}</div>
  </header>

  <div class="stats">
    <div class="stat"><div class="n">{len(watchlist)}</div><div class="l">Tokens watched</div></div>
    <div class="stat"><div class="n">{summary['open_trades']}</div><div class="l">Open paper trades</div></div>
    <div class="stat"><div class="n">{_fmt_usd(summary['realized_pnl_usd'])}</div><div class="l">Realized paper PnL</div></div>
    <div class="stat"><div class="n">{_fmt_usd(summary['unrealized_pnl_usd'])}</div><div class="l">Unrealized paper PnL</div></div>
    <div class="stat"><div class="n">{win}</div><div class="l">Win rate (closed)</div></div>
  </div>
  <p class="muted" style="font-size:13px">Strategy: {html.escape(summary['strategy'])}. Paper trades only — no real funds. Every entry/exit with its observed price is recorded in <code>ledger.json</code> next to this page, so PnL can be recomputed by anyone.</p>

  <h2>Risk-scored watchlist</h2>
  {cards}

  <h2>Paper-trade ledger</h2>
  {_ledger_rows(ledger, watchlist)}

  <h2>How the risk score works</h2>
  <p class="muted" style="font-size:13px">Score 0–100, higher = riskier. Components: holder concentration (top-10 token accounts' share of supply, 0–30) · DEX liquidity depth (0–25) · active mint authority (+10) · active freeze authority (+10) · 24h volume / market-cap ratio (0–10) · token age from oldest DEX pair (0–10) · market-cap size (0–5). Missing data scores worst-case. Full formula in the README. Note: largest-account concentration includes LP vaults and exchange wallets, so it is an upper bound on true holder concentration.</p>

  <footer>
    LongTail Sentinel by Eleenskie · Built for the Superteam × CoinGecko Long Tail Hackathon (AI Agents track).<br>
    Data: CoinGecko API (trending, Solana-ecosystem markets, mint lookup) · Solana RPC <code>getAccountInfo</code>, <code>getTokenSupply</code>, <code>getTokenLargestAccounts</code> · DexScreener public API.<br>
    This is a research tool, not financial advice. Paper-trading results do not predict real returns.
  </footer>
</div>
</body>
</html>"""
    out = os.path.join(OUT_DIR, "index.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(page)
    # Ship the raw data next to the page for auditability.
    with open(os.path.join(OUT_DIR, "watchlist.json"), "w", encoding="utf-8") as f:
        json.dump(watchlist, f, indent=2)
    with open(os.path.join(OUT_DIR, "ledger.json"), "w", encoding="utf-8") as f:
        json.dump(ledger, f, indent=2)
    return out
