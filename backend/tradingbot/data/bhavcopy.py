"""NSE F&O bhavcopy: real end-of-day prices for every index option, free from NSE's archive.

NSE publishes one file per trading day. Two formats exist:
  - UDiFF (from 8 Jul 2024): content/fo/BhavCopy_NSE_FO_0_0_0_YYYYMMDD_F_0000.csv.zip
  - legacy (before that):    content/historical/DERIVATIVES/YYYY/MON/foDDMONYYYYbhav.csv.zip
Both are normalised to one table per symbol and stored at data/options_eod/<SYMBOL>.parquet,
with index futures kept as right == "FUT" (their close gives the market's forward price).
"""

from __future__ import annotations

import io
import logging
import time
import zipfile
from datetime import date, timedelta
from pathlib import Path

import httpx
import pandas as pd

from tradingbot.config import Settings

log = logging.getLogger(__name__)

BASE = "https://nsearchives.nseindia.com/content"
UDIFF_FROM = date(2024, 7, 8)
HEADERS = {
    # NSE's archive refuses requests without a browser-like user agent.
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0 Safari/537.36",
    "Referer": "https://www.nseindia.com/",
}
COLUMNS = ["date", "symbol", "expiry", "strike", "right", "open", "high", "low", "close", "settle",
           "volume", "oi", "underlying"]


def urls(day: date) -> list[str]:
    udiff = f"{BASE}/fo/BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
    mon = day.strftime("%b").upper()
    legacy = f"{BASE}/historical/DERIVATIVES/{day:%Y}/{mon}/fo{day:%d}{mon}{day:%Y}bhav.csv.zip"
    return [udiff, legacy] if day >= UDIFF_FROM else [legacy, udiff]


def parse(raw: bytes, symbols: list[str]) -> pd.DataFrame:
    """Normalise one day's file (either format) to COLUMNS, index options and futures only."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        df = pd.read_csv(z.open(z.namelist()[0]))
    if "TckrSymb" in df.columns:  # UDiFF
        df = df[df["TckrSymb"].isin(symbols) & df["FinInstrmTp"].isin(["IDO", "IDF"])]
        out = pd.DataFrame({
            "date": pd.to_datetime(df["TradDt"]), "symbol": df["TckrSymb"],
            "expiry": pd.to_datetime(df["XpryDt"]),
            "strike": df["StrkPric"].fillna(0.0).astype(float),
            "right": df["OptnTp"].where(df["FinInstrmTp"] == "IDO", "FUT"),
            "open": df["OpnPric"], "high": df["HghPric"], "low": df["LwPric"], "close": df["ClsPric"],
            "settle": df["SttlmPric"], "volume": df["TtlTradgVol"], "oi": df["OpnIntrst"],
            "underlying": df["UndrlygPric"],
        })
    else:  # legacy
        df = df[df["SYMBOL"].isin(symbols) & df["INSTRUMENT"].isin(["OPTIDX", "FUTIDX"])]
        out = pd.DataFrame({
            "date": pd.to_datetime(df["TIMESTAMP"], format="%d-%b-%Y"), "symbol": df["SYMBOL"],
            "expiry": pd.to_datetime(df["EXPIRY_DT"], format="%d-%b-%Y"),
            "strike": df["STRIKE_PR"].astype(float),
            "right": df["OPTION_TYP"].where(df["INSTRUMENT"] == "OPTIDX", "FUT"),
            "open": df["OPEN"], "high": df["HIGH"], "low": df["LOW"], "close": df["CLOSE"],
            "settle": df["SETTLE_PR"], "volume": df["CONTRACTS"], "oi": df["OPEN_INT"],
            "underlying": float("nan"),
        })
    return out[COLUMNS].reset_index(drop=True)


def fetch_day(client: httpx.Client, day: date, symbols: list[str]) -> pd.DataFrame | None:
    """One trading day's rows, or None if NSE has no file (weekend, holiday, not published yet)."""
    for url in urls(day):
        r = client.get(url)
        if r.status_code == 200 and r.content[:2] == b"PK":
            return parse(r.content, symbols)
    return None


def path(settings: Settings, symbol: str) -> Path:
    folder = settings.data_path / "options_eod"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{symbol}.parquet"


def load(settings: Settings, symbol: str) -> pd.DataFrame:
    p = path(settings, symbol)
    return pd.read_parquet(p) if p.exists() else pd.DataFrame(columns=COLUMNS)


def _save(settings: Settings, rows: list[pd.DataFrame], symbols: list[str]) -> None:
    if not rows:
        return
    new = pd.concat(rows)
    for sym in symbols:
        both = pd.concat([load(settings, sym), new[new["symbol"] == sym]])
        both = both.drop_duplicates(["date", "expiry", "strike", "right"], keep="last")
        both.sort_values(["date", "expiry", "right", "strike"]).to_parquet(path(settings, sym), index=False)


def download(settings: Settings, start: date, end: date, symbols: list[str] | None = None,
             pause_s: float = 0.35) -> dict[str, int]:
    """Fetch every weekday in [start, end] not already stored. Saves every 25 days, so it can resume."""
    symbols = symbols or list(settings.instruments)
    have = set()
    for sym in symbols:
        have |= set(pd.to_datetime(load(settings, sym)["date"]).dt.date)
    days = [start + timedelta(n) for n in range((end - start).days + 1)]
    todo = [d for d in days if d.weekday() < 5 and d not in have]
    stats = {"fetched": 0, "missing": 0}
    rows: list[pd.DataFrame] = []
    with httpx.Client(headers=HEADERS, timeout=30, follow_redirects=True) as client:
        for n, day in enumerate(todo, 1):
            try:
                df = fetch_day(client, day, symbols)
            except (httpx.HTTPError, zipfile.BadZipFile, KeyError, ValueError) as exc:
                log.warning("%s: %s", day, exc)
                df = None
            if df is None or df.empty:
                stats["missing"] += 1
            else:
                rows.append(df)
                stats["fetched"] += 1
            if len(rows) >= 25 or n == len(todo):
                _save(settings, rows, symbols)
                rows = []
                log.info("bhavcopy %d/%d days (%s)", n, len(todo), day)
            time.sleep(pause_s)
    return stats
