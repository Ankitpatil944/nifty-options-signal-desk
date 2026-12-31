"""Paper trading account on top of the journal.

Every live suggestion is a simulated fill: bought at the option's live Kite price (or the model
price when there's no quote), marked to market while open, and sold at the live price when the
index hits the stop or target, or at square-off. These functions turn that state into the
account, positions and order book the dashboard shows. They're pure, so they're easy to test.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from tradingbot.positions import Position


@dataclass
class Mark:
    """Latest valuation of an open position."""
    leg_prices: list[float]
    value: float            # per unit, + for bought legs, - for sold legs
    spot: float             # index price used for the mark
    priced_by: str          # market | model
    ts: str


def invested(pos: Position) -> float:
    """Cash tied up: premium paid for a bought option, worst-case loss (margin proxy) for a spread."""
    if pos.option is None:
        return 0.0
    per_unit = pos.option.entry_value if not pos.option.is_credit else pos.option.max_loss_per_unit
    return round(per_unit * pos.qty, 2)


def position_view(sid: int, pos: Position, mark: Mark | None, symbols: list[str | None]) -> dict[str, Any]:
    opt = pos.option
    assert opt is not None
    sig = pos.signal
    value = mark.value if mark else opt.entry_value
    pnl = (value - opt.entry_value) * pos.qty
    cash = invested(pos)
    span = sig.target - sig.stop
    spot = mark.spot if mark else pos.entry_spot
    legs = []
    for i, leg in enumerate(opt.legs):
        legs.append({
            "tradingsymbol": symbols[i] if i < len(symbols) else None,
            "label": leg.label(opt.prefix), "action": leg.action, "right": leg.right,
            "strike": leg.strike, "expiry": leg.expiry.isoformat(),
            "avg": round(leg.premium, 2),
            "ltp": round(mark.leg_prices[i], 2) if mark else round(leg.premium, 2),
        })
    return {
        "id": sid, "symbol": sig.symbol, "side": str(sig.side), "strategy": sig.strategy, "reason": sig.reason,
        "contract": opt.describe(), "structure": opt.structure, "legs": legs,
        "lots": pos.lots, "lot_size": pos.lot_size, "qty": pos.qty,
        "avg": round(opt.entry_value, 2), "ltp": round(value, 2),
        "pnl": round(pnl, 2), "pnl_pct": round(pnl / cash * 100, 2) if cash else None,
        "invested": cash, "opened_at": pos.entry_ts.isoformat(),
        "entry_spot": round(pos.entry_spot, 2), "spot": round(spot, 2),
        "stop": round(sig.stop, 2), "target": round(sig.target, 2),
        "initial_stop": round(pos.initial_stop if pos.initial_stop is not None else sig.stop, 2),
        # Where the index sits between stop (0) and target (1), for the progress bar.
        "progress": round((spot - sig.stop) / span, 4) if span else None,
        "entry_progress": round((pos.entry_spot - sig.stop) / span, 4) if span else None,
        "priced_by": mark.priced_by if mark else opt.legs[0].priced_by,
        "marked_at": mark.ts if mark else None,
    }


def account(capital: float, realised_before_today: float, today_rows: list[dict[str, Any]],
            views: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [r for r in today_rows if r["status"] != "OPEN" and r.get("pnl") is not None]
    realised_today = sum(r["pnl"] for r in closed)
    unrealised = sum(v["pnl"] for v in views)
    tied_up = sum(v["invested"] for v in views)
    start_of_day = capital + realised_before_today
    equity = start_of_day + realised_today + unrealised
    wins = sum(1 for r in closed if r["pnl"] > 0)
    return {
        "capital": round(capital, 2),
        "start_of_day": round(start_of_day, 2),
        "equity": round(equity, 2),
        "cash": round(start_of_day + realised_today - tied_up, 2),
        "invested": round(tied_up, 2),
        "realised_today": round(realised_today, 2),
        "unrealised": round(unrealised, 2),
        "day_pnl": round(realised_today + unrealised, 2),
        "day_pnl_pct": round((realised_today + unrealised) / start_of_day * 100, 2) if start_of_day else None,
        "total_pnl": round(equity - capital, 2),
        "charges_today": round(sum(r.get("charges") or 0 for r in closed), 2),
        "trades_today": len(today_rows),
        "closed_today": len(closed),
        "wins_today": wins,
        "open_positions": len(views),
    }


def orders(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order book: one fill per leg at entry and, once closed, one per leg at exit. Newest first."""
    out: list[dict[str, Any]] = []
    for r in rows:
        opt = r.get("option") or {}
        legs = opt.get("legs") or []
        exits = r.get("exit_legs") or []
        for i, leg in enumerate(legs):
            name = leg.get("tradingsymbol") or f"{opt.get('prefix', r['symbol'])} {leg['strike']:.0f} {leg['right']}"
            out.append({"id": f"{r['id']}-{i}-in", "signal_id": r["id"], "ts": r["created_at"],
                        "instrument": name, "action": leg["action"], "qty": r["qty"],
                        "price": leg["premium"], "kind": "ENTRY", "priced_by": leg.get("priced_by")})
            if r["status"] != "OPEN" and r.get("exit_at"):
                if i < len(exits):
                    price = exits[i]["price"]
                    priced = exits[i].get("priced_by")
                else:
                    price, priced = None, None
                out.append({"id": f"{r['id']}-{i}-out", "signal_id": r["id"], "ts": r["exit_at"],
                            "instrument": name, "action": "SELL" if leg["action"] == "BUY" else "BUY",
                            "qty": r["qty"], "price": price, "kind": r["status"], "priced_by": priced})
    return sorted(out, key=lambda o: o["ts"], reverse=True)
