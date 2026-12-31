"""Profit levels and how often ORB trades have reached them.

A level is a distance in R (the trade's initial risk in index points) in the trade's favour. From
an 11-year backtest we keep each trade's maximum favourable excursion (MFE): the furthest the index
moved its way before the trade ended. The chance of reaching a level is the share of past trades
whose MFE got there. For an open trade it is conditional on how far this one has already come:
P(reach L | already reached b) = #(MFE >= L) / #(MFE >= b).

These are historical frequencies from a model-priced backtest, not a forecast.
"""

from __future__ import annotations

import json
import logging
from bisect import bisect_left
from datetime import datetime
from typing import Any

import pandas as pd

from tradingbot.config import ExitConfig, Settings
from tradingbot.positions import Position

log = logging.getLogger(__name__)

LEVELS = (0.5, 1.0, 1.5, 2.0, 2.5, 3.0)
FILE = "level_stats.json"


def _params(settings: Settings) -> dict[str, float]:
    return dict(settings.strategies["orb"].params)


def build(settings: Settings) -> dict[str, Any]:
    """Backtest ORB over all stored history with a fixed stop (no profit lock) and record MFEs."""
    from tradingbot.api import load_frames, load_vol
    from tradingbot.backtest import engine
    from tradingbot.strategies import build as build_strategy

    s = settings.model_copy(update={
        "exits": ExitConfig(),
        "risk": settings.risk.model_copy(update={"max_lots": 1, "risk_per_trade_pct": 100.0,
                                                 "max_daily_loss_pct": 100.0, "max_drawdown_pct": None,
                                                 "capital": 10_000_000}),
    })
    syms = list(settings.instruments)
    frames, _ = load_frames(s, syms)
    params = _params(settings)
    req = engine.BacktestRequest(syms, "orb", params, "options")
    trades = engine.run(s, build_strategy("orb", **params), frames, req, load_vol(s, frames)).trades
    out: dict[str, Any] = {"built_at": datetime.now().isoformat(timespec="seconds"), "params": params,
                           "first": str(trades["entry_ts"].min())[:10], "last": str(trades["entry_ts"].max())[:10],
                           "symbols": {}}
    for sym, grp in trades.groupby("symbol"):
        out["symbols"][sym] = {"n": len(grp), "mfe": sorted(round(float(x), 3) for x in grp["mfe_r"])}
    return out


def load_or_build(settings: Settings) -> dict[str, Any] | None:
    path = settings.data_path / FILE
    if path.exists():
        try:
            data = json.loads(path.read_text())
            if data.get("params") == _params(settings):
                return data
        except (OSError, ValueError):
            log.warning("could not read %s; rebuilding", path)
    try:
        data = build(settings)
    except Exception:
        log.exception("could not build level stats")
        return None
    path.write_text(json.dumps(data))
    return data


def _count_ge(sorted_mfe: list[float], x: float) -> int:
    return len(sorted_mfe) - bisect_left(sorted_mfe, x - 1e-9)


def chance(sorted_mfe: list[float], level: float, reached: float = 0.0) -> float | None:
    """Share of past trades that got to `level` R, among those that got at least to `reached` R."""
    if reached >= level:
        return 1.0
    base = _count_ge(sorted_mfe, max(reached, 0.0))
    return _count_ge(sorted_mfe, level) / base if base else None


def table(stats: dict[str, Any] | None) -> dict[str, Any]:
    """Unconditional chances per symbol, for the dashboard before any trade is open."""
    if not stats:
        return {"ready": False}
    return {
        "ready": True, "first": stats.get("first"), "last": stats.get("last"),
        "symbols": {sym: {"n": d["n"], "levels": [{"r": lv, "chance": chance(d["mfe"], lv)} for lv in LEVELS]}
                    for sym, d in stats["symbols"].items()},
    }


def for_position(pos: Position, spot: float, value_now: float, ts: pd.Timestamp,
                 stats: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Each level's index price, the option's estimated value and P&L there, and the chance of getting there."""
    sig = pos.signal
    sign = sig.side.sign
    initial = pos.initial_stop if pos.initial_stop is not None else sig.stop
    risk = float(abs(pos.entry_spot - initial))
    if risk <= 0 or pos.option is None:
        return []
    # Plain floats: prices can arrive as numpy scalars, which the JSON encoder rejects.
    entry, spot = float(pos.entry_spot), float(spot)
    best = float(pos.best) if pos.best is not None else spot
    reached = max(0.0, (best - entry) * sign / risk, (spot - entry) * sign / risk)
    # The model misses today's real IV; shift its prices by today's gap between live and model.
    offset = value_now - pos.value_at(spot, ts)
    mfe = ((stats or {}).get("symbols") or {}).get(sig.symbol, {}).get("mfe")
    out = []
    for lv in LEVELS:
        index = entry + sign * lv * risk
        est = float(max(0.05, pos.value_at(index, ts) + offset))
        out.append({
            "r": lv, "index": round(index, 2), "option": round(est, 2),
            "pnl": round((est - pos.option.entry_value) * pos.qty, 2),
            "reached": bool(reached >= lv),
            "chance": round(c, 4) if mfe and (c := chance(mfe, lv, reached)) is not None else None,
        })
    return out
