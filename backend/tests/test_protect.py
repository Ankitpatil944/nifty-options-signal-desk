"""Profit protection: the stop only tightens, and only after the trigger."""

import pandas as pd

from tradingbot.backtest.fills import protected_stop
from tradingbot.config import ExitConfig
from tradingbot.positions import Position
from tradingbot.strategies.base import Side, Signal

LOCK = ExitConfig(protect="lock", trigger_r=0.75, lock=0.3)


def test_short_lock_waits_for_trigger_then_locks_part_of_the_move() -> None:
    # Short from 100, stop 110 (R = 10). Best 94 is only 0.6R: no change.
    assert protected_stop(Side.SHORT, 100, 110, 110, 94, LOCK) == 110
    # Best 90 is 1R: keep 30% of the 10-point move, stop at 97.
    assert protected_stop(Side.SHORT, 100, 110, 110, 90, LOCK) == 97
    # Never loosens.
    assert protected_stop(Side.SHORT, 100, 110, 96, 90, LOCK) == 96


def test_none_never_moves_and_trail_follows_long() -> None:
    assert protected_stop(Side.LONG, 100, 90, 90, 150, ExitConfig()) == 90
    trail = ExitConfig(protect="trail", trigger_r=1.0, trail_r=1.0)
    assert protected_stop(Side.LONG, 100, 90, 90, 125, trail) == 115


def test_position_protect_and_exit_label() -> None:
    sig = Signal(pd.Timestamp("2026-12-02 10:05", tz="Asia/Kolkata"), "NIFTY", Side.LONG, 100, 90, 130, "orb", "")
    pos = Position(sig, "futures", sig.ts, 100.0, 65)
    assert not pos.protect(105, 99, LOCK)
    assert pos.exit_reason("STOP") == "STOP"
    assert pos.protect(110, 104, LOCK)
    assert pos.signal.stop == 103 and pos.initial_stop == 90 and pos.best == 110
    assert pos.exit_reason("STOP") == "TRAIL"


def test_level_chances_are_conditional_on_progress() -> None:
    from tradingbot.levels import chance
    mfe = [0.0, 0.2, 0.6, 1.1, 1.6, 3.0]          # six past trades
    assert chance(mfe, 1.0) == 3 / 6
    assert chance(mfe, 3.0) == 1 / 6
    assert chance(mfe, 1.0, reached=0.5) == 3 / 4   # among trades that got to 0.5R
    assert chance(mfe, 0.5, reached=0.6) == 1.0


def test_levels_are_json_safe_with_numpy_prices() -> None:
    import json

    import numpy as np

    from tradingbot.config import get_settings
    from tradingbot.levels import for_position
    from tradingbot.positions import open_position

    s = get_settings()
    ts = pd.Timestamp("2026-12-31 10:15", tz="Asia/Kolkata")
    sig = Signal(ts, "NIFTY", Side.LONG, 25145.6, 25032.53, 25488.82, "orb", "")
    pos = open_position(sig, ts, float(np.float64(25145.6)), s, "options")
    pos.lots = 1
    pos.entry_spot = np.float64(25145.6)
    pos.best = np.float64(25190.0)
    stats = {"symbols": {"NIFTY": {"mfe": [0.1, 0.6, 1.2]}}}
    json.dumps(for_position(pos, np.float64(25180.0), np.float64(170.0), ts, stats))


def test_sizing_applies_stop_loss_margin() -> None:
    from datetime import date

    from tradingbot.config import RiskConfig
    from tradingbot.risk import RiskManager

    cfg = RiskConfig(capital=60000, risk_per_trade_pct=10, max_daily_loss_pct=50, max_trades_per_day=4,
                     max_open_positions=2, max_lots=10, stop_loss_margin=1.3)
    rm = RiskManager(cfg)
    # Budget 6,000. A lot estimated at 5,000 would fit raw, but 5,000 x 1.3 = 6,500 does not.
    assert not rm.evaluate(date(2026, 12, 31), 5000).allowed
    assert rm.evaluate(date(2026, 12, 31), 2000).lots == 2   # 6,000 / 2,600


def test_event_calendar_skips_rbi_and_budget_days_only() -> None:
    from datetime import date

    from tradingbot.events import skip_reason

    assert "RBI" in (skip_reason(date(2026, 12, 4)) or "")      # RBI policy decision
    assert "Budget" in (skip_reason(date(2024, 7, 23)) or "")   # Union Budget
    assert skip_reason(date(2024, 6, 4)) is None                # election results: keep trading
    assert skip_reason(date(2026, 12, 31)) is None
