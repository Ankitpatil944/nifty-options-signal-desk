"""Paper trading: fills at live option prices, tick-level exits, account maths, restart recovery."""

from __future__ import annotations

import asyncio
from datetime import date

import pandas as pd

from tradingbot import paper
from tradingbot.journal import Journal
from tradingbot.live.runner import LiveRunner
from tradingbot.positions import open_position
from tradingbot.strategies.base import Side, Signal

TZ = "Asia/Kolkata"


class FakeQuotes:
    def __init__(self) -> None:
        self.prices: dict[str, float] = {}

    def tradingsymbol(self, prefix, expiry, strike, right) -> str:
        return f"{prefix}{strike:.0f}{right}"

    def ltp(self, names: list[str]) -> dict[str, float]:
        return {n: self.prices[n] for n in names if n in self.prices}

    def expiries(self, prefix):
        return None


def _runner(settings, tmp_path, quotes: FakeQuotes) -> LiveRunner:
    cfg = settings.model_copy(deep=True)
    cfg.risk.capital = 60_000
    cfg.risk.risk_per_trade_pct = 50     # room for one lot whatever the premium
    r = LiveRunner(cfg, Journal(tmp_path / "j.db"))
    r.source, r._quotes = "kite", quotes
    r.risk.roll(date.today())
    return r


def _open(r: LiveRunner, quotes: FakeQuotes) -> int:
    now = pd.Timestamp.now(tz=TZ).replace(hour=10, minute=0, second=0, microsecond=0)
    sig = Signal(now, "NIFTY", Side.LONG, 24000.0, 23950.0, 24150.0, "orb", "test")
    quotes.prices = {"NIFTY24000CE": 120.0}
    pos = open_position(sig, now, 24000.0, r.settings, "options", quote=r._quote_fn(), option_mode="buy")
    pos.lots = 1
    asyncio.run(r._emit(r.strategies[0], pos))
    return next(iter(r.open))


def test_paper_fill_uses_live_prices_and_exits_on_tick(settings, tmp_path) -> None:
    quotes = FakeQuotes()
    r = _runner(settings, tmp_path, quotes)
    sid = _open(r, quotes)
    pos = r.open[sid]
    assert pos.option.legs[0].premium == 120.0 and pos.option.legs[0].priced_by == "market"

    quotes.prices["NIFTY24000CE"] = 150.0
    asyncio.run(r._mark_all())
    view = r.paper_snapshot()["positions"][0]
    assert view["ltp"] == 150.0 and view["pnl"] == 30.0 * pos.qty and view["priced_by"] == "market"

    quotes.prices["NIFTY24000CE"] = 190.0
    ts = pd.Timestamp.now(tz=TZ).replace(hour=11, minute=0)
    asyncio.run(r._on_tick("NIFTY", ts, 24160.0))       # through the target
    assert not r.open
    row = r.journal.get(sid)
    assert row["status"] == "TARGET" and row["exit_legs"][0] == {"price": 190.0, "priced_by": "market"}
    assert row["pnl"] == round(70.0 * pos.qty - row["charges"], 2)

    snap = r.paper_snapshot()
    assert snap["account"]["realised_today"] == row["pnl"]
    assert snap["account"]["equity"] == round(60_000 + row["pnl"], 2)
    assert [o["action"] for o in snap["orders"]] == ["SELL", "BUY"]


def test_restart_resumes_todays_open_positions(settings, tmp_path) -> None:
    quotes = FakeQuotes()
    r = _runner(settings, tmp_path, quotes)
    sid = _open(r, quotes)

    again = _runner(settings, tmp_path, quotes)
    again._restore_account("kite")
    assert list(again.open) == [sid]
    assert again.risk.trades_today == 1 and again.risk.open_positions == 1
    assert again.leg_symbols[sid] == ["NIFTY24000CE"]


def test_account_cash_and_equity() -> None:
    rows = [{"status": "TARGET", "pnl": 900.0, "charges": 60.0}, {"status": "OPEN", "pnl": None}]
    views = [{"pnl": -300.0, "invested": 7_800.0}]
    a = paper.account(60_000, 1_000, rows, views)
    assert a["start_of_day"] == 61_000
    assert a["equity"] == 61_600 and a["cash"] == 61_000 + 900 - 7_800
    assert a["day_pnl"] == 600 and a["trades_today"] == 2 and a["wins_today"] == 1


def test_lots_are_capped_by_available_cash(settings, tmp_path) -> None:
    quotes = FakeQuotes()
    r = _runner(settings, tmp_path, quotes)          # 60k account, huge risk budget
    quotes.prices = {"NIFTY24000CE": 300.0}          # 1 lot = 300 x 65 = 19,500
    now = pd.Timestamp.now(tz=TZ).replace(hour=10, minute=0, second=0, microsecond=0)
    r.history = {"NIFTY": pd.DataFrame()}
    sig = Signal(now, "NIFTY", Side.LONG, 24000.0, 23950.0, 24150.0, "orb", "test")

    class OneShot:
        name = "orb"
        label = "test"

        def prepare(self, df):
            return df

        def check(self, df, i, symbol):
            return sig

    r.strategies = [OneShot()]
    r.last_price["NIFTY"] = {"price": 24000.0}
    candle = type("C", (), {"start": now - pd.Timedelta(minutes=5)})()
    asyncio.run(r._scan("NIFTY", candle))
    pos = next(iter(r.open.values()))
    assert pos.lots == 3                             # 60,000 // 19,500
