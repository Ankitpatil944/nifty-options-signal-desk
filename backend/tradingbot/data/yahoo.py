"""Free real index candles from Yahoo Finance (optional `yfinance` dependency).

Yahoo only keeps recent intraday history: about 60 days of 5-minute bars and 7 days of 1-minute
bars. Enough for a first real-data check; use Kite for longer history.
"""

from __future__ import annotations

import pandas as pd

TICKERS = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "INDIAVIX": "^INDIAVIX"}
PERIOD = {1: "7d", 5: "60d", 15: "60d", 60: "730d"}


def download(symbol: str, interval: int = 5) -> pd.DataFrame:
    try:
        import yfinance as yf
    except ImportError as exc:  # pragma: no cover - optional install
        raise RuntimeError("yfinance is not installed. Run: pip install -e .[yahoo]") from exc
    if symbol not in TICKERS:
        raise ValueError(f"no Yahoo ticker for {symbol}")
    if interval not in PERIOD:
        raise ValueError(f"Yahoo intraday intervals supported here: {sorted(PERIOD)}")
    raw = yf.download(TICKERS[symbol], interval=f"{interval}m", period=PERIOD[interval],
                      progress=False, auto_adjust=False)
    if raw.empty:
        raise RuntimeError(f"Yahoo returned no data for {symbol}")
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    df = raw.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
    # Yahoo sometimes appends a partial bar for the current minute; keep regular-session bars only.
    times = df.index.tz_convert("Asia/Kolkata").time
    keep = (times >= pd.Timestamp("09:15").time()) & (times < pd.Timestamp("15:30").time())
    return df[keep]
