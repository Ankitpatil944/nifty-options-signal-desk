"""Exit rules shared by the backtester and the live signal journal, so both score trades identically."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tradingbot.strategies.base import Side

if TYPE_CHECKING:
    from tradingbot.config import ExitConfig


def check_exit(side: Side, stop: float, target: float, open_: float, high: float,
               low: float) -> tuple[str, float] | None:
    """Return (reason, underlying exit price) if this bar ends the trade.

    Gaps through a level fill at the open. If one bar touches both stop and target we can't know
    which came first from OHLC alone, so we assume the stop (the pessimistic choice).
    """
    if side is Side.LONG:
        if open_ <= stop:
            return "STOP", open_
        if open_ >= target:
            return "TARGET", open_
        if low <= stop:
            return "STOP", stop
        if high >= target:
            return "TARGET", target
    else:
        if open_ >= stop:
            return "STOP", open_
        if open_ <= target:
            return "TARGET", open_
        if high >= stop:
            return "STOP", stop
        if low <= target:
            return "TARGET", target
    return None


def protected_stop(side: Side, entry: float, initial_stop: float, stop: float, best: float,
                   rule: ExitConfig) -> float:
    """The stop after profit protection, given the best index price reached so far.

    Returns `stop` unchanged until the trade is up `rule.trigger_r` R. Never loosens the stop.
    """
    risk = abs(entry - initial_stop)
    if rule.protect == "none" or risk <= 0:
        return stop
    sign = side.sign
    gain = (best - entry) * sign
    if gain < rule.trigger_r * risk:
        return stop
    if rule.protect == "breakeven":
        new = entry
    elif rule.protect == "trail":
        new = best - sign * rule.trail_r * risk
    else:  # lock
        new = entry + sign * gain * rule.lock
    return max(stop, new) if side is Side.LONG else min(stop, new)
