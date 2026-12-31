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
