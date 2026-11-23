from __future__ import annotations

from datetime import date

import pandas as pd

from tests.conftest import make_bars
from tradingbot.backtest import engine
from tradingbot.data.store import CandleStore
from tradingbot.strategies.base import Side, Signal, Strategy


def test_expiry_history_picks_rule_in_force(settings) -> None:
    nifty = settings.instruments["NIFTY"]
    assert nifty.expiry_on(date(2017, 6, 1)) == ("monthly", 3)
    assert nifty.expiry_on(date(2022, 6, 1)) == ("weekly", 3)
    assert nifty.expiry_on(date(2026, 1, 5)) == ("weekly", 1)


def _bars(day: str, n: int, price: float) -> pd.DataFrame:
    idx = pd.date_range(f"{day} 09:15", periods=n, freq="1min", tz="Asia/Kolkata")
    return pd.DataFrame({"open": price, "high": price + 1, "low": price - 1, "close": price, "volume": 0.0}, index=idx)


def test_load_bars_stitches_real_sources_by_whole_day(tmp_path) -> None:
    store = CandleStore(tmp_path)
    store.save("NIFTY", 1, pd.concat([_bars("2025-03-03", 375, 100), _bars("2025-03-04", 375, 100)]), "kaggle")
    five = pd.concat([_bars("2025-03-04", 375, 200), _bars("2025-03-05", 375, 200)])
    store.save("NIFTY", 5, five.iloc[::5], "yahoo")
    store.save("NIFTY", 60, _bars("2025-03-06", 375, 300).iloc[::60], "synthetic")  # ignored: real data exists
    df, info = store.load_bars("NIFTY", 5)
    by_day = df["close"].groupby(df.index.normalize()).first()
    assert list(by_day) == [100, 100, 200]          # 4 Mar comes from the finer (1m) dataset only
    assert info["source"] == "kaggle+yahoo"


class LongFirstBar(Strategy):
    name = "long_first"
    label = description = "test"
    default_params: dict = {}
    param_grid: dict = {}

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        return df

    def check(self, df: pd.DataFrame, i: int, symbol: str) -> Signal | None:
        if i != 2:
            return None
        c = df["close"].iat[i]
        return Signal(df.index[i], symbol, Side.LONG, c, c - 40, c + 80, self.name, "test")


def test_higher_implied_vol_costs_an_option_buyer_more(settings) -> None:
    """Same index path, two volatility levels: the trade bought at higher IV pays more premium,
    and with a flat index it loses more to time decay - proving `vol` reaches option pricing."""
    bars = make_bars([(24000, 24005, 23995, 24000)] * 40)
    req = engine.BacktestRequest(["NIFTY"], "long_first", instrument="options", option_mode="buy")
    cfg = settings.model_copy(deep=True)
    cfg.risk.capital = 10_000_000
    results = {}
    for iv in (0.10, 0.25):
        vol = {"NIFTY": pd.Series(iv, index=bars.index)}
        results[iv] = engine.run(cfg, LongFirstBar(), {"NIFTY": bars}, req, vol).trades.iloc[0]
    assert results[0.25]["entry_value"] > results[0.10]["entry_value"]
    per_lot = {iv: (t["exit_value"] - t["entry_value"]) for iv, t in results.items()}
    assert per_lot[0.25] < per_lot[0.10] < 0


def test_merge_adds_days_without_wiping_history(tmp_path) -> None:
    store = CandleStore(tmp_path)
    store.save("NIFTY", 1, pd.concat([_bars("2025-03-03", 375, 100), _bars("2025-03-04", 375, 100)]), "kaggle")
    store.merge("NIFTY", 1, pd.concat([_bars("2025-03-04", 375, 150), _bars("2025-03-05", 375, 150)]), "kite")
    df = store.load("NIFTY", 1)
    by_day = df["close"].groupby(df.index.normalize()).first()
    assert list(by_day) == [100, 150, 150]            # history kept, overlap replaced by the new data
    assert store.source("NIFTY", 1) == "kaggle+kite"
