"""Verifiable paper-trade ledger.

The agent opens hypothetical (paper) positions on tokens that pass its
risk filter and records every entry/exit in data/ledger.json with UTC
timestamps and the CoinGecko price observed at that moment. Anyone can
recompute PnL from the recorded prices — that is the point: the ledger
is the agent's public track record, not a marketing number.

Strategy (fixed, documented, deliberately simple):
  - Position size: $100 paper notional per trade.
  - Entry: risk score <= 49 (LOW or MODERATE) AND DEX liquidity >= $25k
    AND no open position in the same token.
  - Exit: +50% take-profit, -30% stop-loss, or 72h time exit,
    whichever comes first. Checked on every agent run.
"""

import json
import os
from datetime import datetime, timezone

LEDGER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "ledger.json")

POSITION_USD = 100.0
TAKE_PROFIT_PCT = 50.0
STOP_LOSS_PCT = -30.0
MAX_HOLD_HOURS = 72
MAX_ENTRY_SCORE = 49
MIN_ENTRY_LIQUIDITY_USD = 25_000


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load():
    if os.path.exists(LEDGER_PATH):
        with open(LEDGER_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"trades": [], "created_at": _now_iso()}


def save(ledger):
    os.makedirs(os.path.dirname(LEDGER_PATH), exist_ok=True)
    ledger["updated_at"] = _now_iso()
    with open(LEDGER_PATH, "w", encoding="utf-8") as f:
        json.dump(ledger, f, indent=2)


def _open_trade_for(ledger, coin_id):
    for t in ledger["trades"]:
        if t["coin_id"] == coin_id and t["status"] == "open":
            return t
    return None


def _close(trade, exit_price, reason):
    qty = trade["quantity"]
    pnl_usd = (exit_price - trade["entry_price"]) * qty
    pnl_pct = (exit_price / trade["entry_price"] - 1) * 100 if trade["entry_price"] else 0.0
    trade["status"] = "closed"
    trade["exit_time"] = _now_iso()
    trade["exit_price"] = exit_price
    trade["exit_reason"] = reason
    trade["pnl_usd"] = round(pnl_usd, 4)
    trade["pnl_pct"] = round(pnl_pct, 2)


def update(ledger, watchlist):
    """Apply exit rules to open trades and open new ones from the watchlist.

    watchlist: list of token dicts with coin_id, symbol, name, mint,
    price_usd, risk_score, liquidity_usd.
    Returns (opened, closed) counts for this run.
    """
    now = datetime.now(timezone.utc)
    by_id = {w["coin_id"]: w for w in watchlist}
    opened = closed = 0

    # 1) exits first
    for trade in ledger["trades"]:
        if trade["status"] != "open":
            continue
        w = by_id.get(trade["coin_id"])
        price = w.get("price_usd") if w else None
        if not price:
            continue
        pnl_pct = (price / trade["entry_price"] - 1) * 100
        entry_dt = datetime.strptime(trade["entry_time"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        held_hours = (now - entry_dt).total_seconds() / 3600
        if pnl_pct >= TAKE_PROFIT_PCT:
            _close(trade, price, "take_profit")
            closed += 1
        elif pnl_pct <= STOP_LOSS_PCT:
            _close(trade, price, "stop_loss")
            closed += 1
        elif held_hours >= MAX_HOLD_HOURS:
            _close(trade, price, "time_exit")
            closed += 1

    # 2) entries
    next_id = (max([t["id"] for t in ledger["trades"]], default=0) + 1)
    for w in watchlist:
        price = w.get("price_usd")
        if not price or price <= 0:
            continue
        if w.get("risk_score", 100) > MAX_ENTRY_SCORE:
            continue
        if (w.get("liquidity_usd") or 0) < MIN_ENTRY_LIQUIDITY_USD:
            continue
        if _open_trade_for(ledger, w["coin_id"]):
            continue
        ledger["trades"].append({
            "id": next_id,
            "coin_id": w["coin_id"],
            "symbol": w["symbol"],
            "name": w["name"],
            "mint": w.get("mint"),
            "status": "open",
            "entry_time": _now_iso(),
            "entry_price": price,
            "notional_usd": POSITION_USD,
            "quantity": POSITION_USD / price,
            "entry_risk_score": w.get("risk_score"),
            "exit_time": None,
            "exit_price": None,
            "exit_reason": None,
            "pnl_usd": None,
            "pnl_pct": None,
        })
        next_id += 1
        opened += 1

    return opened, closed


def summary(ledger, watchlist):
    """Aggregate stats; open positions marked to the latest watchlist price."""
    by_id = {w["coin_id"]: w for w in watchlist}
    closed_trades = [t for t in ledger["trades"] if t["status"] == "closed"]
    open_trades = [t for t in ledger["trades"] if t["status"] == "open"]
    realized = sum(t["pnl_usd"] or 0 for t in closed_trades)
    wins = sum(1 for t in closed_trades if (t["pnl_usd"] or 0) > 0)
    unrealized = 0.0
    for t in open_trades:
        w = by_id.get(t["coin_id"])
        price = w.get("price_usd") if w else None
        if price:
            unrealized += (price - t["entry_price"]) * t["quantity"]
    return {
        "total_trades": len(ledger["trades"]),
        "open_trades": len(open_trades),
        "closed_trades": len(closed_trades),
        "realized_pnl_usd": round(realized, 2),
        "unrealized_pnl_usd": round(unrealized, 2),
        "win_rate_pct": round(wins / len(closed_trades) * 100, 1) if closed_trades else None,
        "position_size_usd": POSITION_USD,
        "strategy": f"Entry score<={MAX_ENTRY_SCORE} & liquidity>=${MIN_ENTRY_LIQUIDITY_USD:,}; "
                    f"exit +{TAKE_PROFIT_PCT:.0f}% TP / {STOP_LOSS_PCT:.0f}% SL / {MAX_HOLD_HOURS}h",
    }
