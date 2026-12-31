"""Features describing an opening-range breakout at the moment it happens.

Every value uses only bars up to and including the breakout bar's close, plus completed earlier
days, so the same code serves training (on history) and live filtering (on the live buffer).
Directional features are signed by the trade side: positive means "in the trade's favour".
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from tradingbot.indicators import bars_into_session

FEATURES = [
    "or_width_pct",       # opening range width / price
    "minutes_in",         # minutes from 09:15 to the breakout bar's close
    "gap_s",              # overnight gap, signed
    "prev_ret_s",         # previous day's return, signed
    "ret5_s",             # return over the previous 5 days, signed
    "width_vs_atr",       # range width / 14-day average daily range
    "strength",           # how far the close is past the range edge, in range widths
    "since_open_s",       # move from today's open to the breakout close, signed
    "vs_prev_day_s",      # close vs previous day's high (longs) / low (shorts), in %
    "vix",                # India VIX level (annualised IV)
    "vix_chg",            # VIX change since yesterday's close
    "vix_vs_20d",         # VIX vs its 20-day average
    "other_state_s",      # other index: +1 broke out same way already, -1 opposite way, 0 neither
    "other_since_open_s",  # other index's move since its open, signed
    "failed_before",      # 1 if this index already broke out the other way today
    "dow",                # weekday, 0 = Monday
    "is_banknifty",
]


def _daily(df: pd.DataFrame) -> pd.DataFrame:
    """Per-day stats, shifted so each row only holds what was known before that day's open."""
    d = df.groupby(df.index.normalize()).agg(open=("open", "first"), high=("high", "max"),
                                            low=("low", "min"), close=("close", "last"))
    out = pd.DataFrame(index=d.index)
    out["day_open"] = d["open"]
    out["prev_close"] = d["close"].shift(1)
    out["prev_high"] = d["high"].shift(1)
    out["prev_low"] = d["low"].shift(1)
    out["prev_ret"] = d["close"].pct_change().shift(1)
    out["ret5"] = (d["close"] / d["close"].shift(5) - 1).shift(1)
    out["atr14_pct"] = ((d["high"] - d["low"]) / d["close"]).rolling(14, min_periods=5).mean().shift(1)
    return out


def bar_features(prepared: dict[str, pd.DataFrame], vix: pd.Series | None) -> dict[str, pd.DataFrame]:
    """Unsigned per-bar features for every symbol (ORB-prepared frames). Sign them with `signed`."""
    out: dict[str, pd.DataFrame] = {}
    for sym, df in prepared.items():
        day = df.index.normalize()
        daily = _daily(df).reindex(day)
        daily.index = df.index
        f = pd.DataFrame(index=df.index)
        f["or_high"], f["or_low"], f["close"] = df["or_high"], df["or_low"], df["close"]
        f["or_width_pct"] = df["or_width_pct"]
        f["minutes_in"] = (bars_into_session(df) + 1) * 5
        f["gap"] = daily["day_open"] / daily["prev_close"] - 1
        f["prev_ret"] = daily["prev_ret"]
        f["ret5"] = daily["ret5"]
        f["width_vs_atr"] = df["or_width_pct"] / daily["atr14_pct"]
        f["since_open"] = df["close"] / daily["day_open"] - 1
        f["prev_high"], f["prev_low"] = daily["prev_high"], daily["prev_low"]
        # Which way this index has broken so far today (first break only).
        up = (df["close"] > df["or_high"]).astype(int).groupby(day).cummax()
        dn = (df["close"] < df["or_low"]).astype(int).groupby(day).cummax()
        f["broke_up"], f["broke_dn"] = up, dn
        if vix is not None and sym in vix:
            v = vix[sym].reindex(df.index).ffill()
            vd = v.groupby(day).last()
            f["vix"] = v
            f["vix_chg"] = v / vd.shift(1).reindex(day).to_numpy() - 1
            f["vix_vs_20d"] = v / vd.rolling(20, min_periods=5).mean().shift(1).reindex(day).to_numpy() - 1
        else:
            f["vix"] = f["vix_chg"] = f["vix_vs_20d"] = np.nan
        f["dow"] = df.index.dayofweek
        f["is_banknifty"] = float(sym == "BANKNIFTY")
        out[sym] = f
    return out


def signed(feats: dict[str, pd.DataFrame], sym: str, ts: pd.Timestamp, side_sign: int) -> dict[str, float]:
    """The feature vector for a breakout on `sym` at bar `ts` in direction `side_sign` (+1/-1)."""
    r = feats[sym].loc[ts]
    s = side_sign
    width = r["or_high"] - r["or_low"]
    edge = r["or_high"] if s > 0 else r["or_low"]
    prev_edge = r["prev_high"] if s > 0 else r["prev_low"]
    others = [o for o in feats if o != sym]
    other_state, other_move = 0.0, np.nan
    if others and ts in feats[others[0]].index:
        o = feats[others[0]].loc[ts]
        same = o["broke_up"] if s > 0 else o["broke_dn"]
        opp = o["broke_dn"] if s > 0 else o["broke_up"]
        other_state = float(same) - float(opp)
        other_move = s * o["since_open"]
    return {
        "or_width_pct": r["or_width_pct"],
        "minutes_in": r["minutes_in"],
        "gap_s": s * r["gap"],
        "prev_ret_s": s * r["prev_ret"],
        "ret5_s": s * r["ret5"],
        "width_vs_atr": r["width_vs_atr"],
        "strength": s * (r["close"] - edge) / width if width > 0 else np.nan,
        "since_open_s": s * r["since_open"],
        "vs_prev_day_s": s * (r["close"] - prev_edge) / r["close"],
        "vix": r["vix"],
        "vix_chg": r["vix_chg"],
        "vix_vs_20d": r["vix_vs_20d"],
        "other_state_s": other_state,
        "other_since_open_s": other_move,
        "failed_before": float(r["broke_dn"] if s > 0 else r["broke_up"]),
        "dow": r["dow"],
        "is_banknifty": r["is_banknifty"],
    }
