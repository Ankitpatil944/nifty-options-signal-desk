"""Command line entry point: `tradingbot --help`."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, timedelta
from typing import Annotated

import typer

from tradingbot.config import Settings, get_settings
from tradingbot.data.store import CandleStore

app = typer.Typer(add_completion=False, no_args_is_help=True, help="NIFTY / BANKNIFTY options signal engine")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

SymbolsOpt = Annotated[list[str] | None, typer.Option("--symbol", "-s", help="Repeatable. Default: all")]


def _symbols(symbols: list[str] | None) -> list[str]:
    return symbols or list(get_settings().instruments)


@app.command()
def synth(days: int = 500, symbols: SymbolsOpt = None, seed: int = 7) -> None:
    """Generate synthetic 1-minute history so everything runs without a Kite subscription."""
    from tradingbot.data import synthetic

    settings = get_settings()
    store = CandleStore(settings.data_path, settings.timezone)
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=int(days * 1.45))
    seeds = {"NIFTY": (24500.0, 0.14), "BANKNIFTY": (52000.0, 0.17)}
    for sym in _symbols(symbols):
        px, vol = seeds.get(sym, (20000.0, 0.15))
        df = synthetic.generate(sym, start.isoformat(), end.isoformat(), px, vol, seed)
        typer.echo(f"{sym}: {len(df):,} synthetic bars -> {store.save(sym, 1, df, 'synthetic')}")


@app.command()
def login() -> None:
    """Daily Kite login: opens the login URL, then exchanges the request_token for an access token."""
    import webbrowser

    from tradingbot.data import kite

    settings = get_settings()
    url = kite.login_url(settings)
    typer.echo(f"Log in here (opening browser):\n  {url}")
    webbrowser.open(url)
    raw = typer.prompt("Paste the whole redirect URL (or just the request_token)").strip()
    # Accept the full address-bar URL: pull request_token out of it, ignoring other parameters.
    from urllib.parse import parse_qs, urlparse

    token = parse_qs(urlparse(raw).query).get("request_token", [raw])[0].split("&")[0].strip().strip("\"'")
    kite.complete_login(settings, token)
    typer.echo("Kite session saved for today.")


@app.command()
def download(days: int = 365, symbols: SymbolsOpt = None) -> None:
    """Download 1-minute index and India VIX history from Kite and merge it into the local store."""
    from tradingbot.data import kite

    settings = get_settings()
    for line in kite.save_recent(settings, symbols or [*settings.instruments, "INDIAVIX"], days):
        typer.echo(line)


KAGGLE_DATASET = "debashis74017/nifty-50-minute-data"
KAGGLE_FILES = {"NIFTY": "NIFTY 50_minute.csv", "BANKNIFTY": "NIFTY BANK_minute.csv",
                "INDIAVIX": "INDIA VIX_minute.csv"}


def _import_csv(path: str, symbol: str, source: str, interval: int = 1) -> None:
    import pandas as pd

    settings = get_settings()
    df = pd.read_csv(path)
    ts_col = next(c for c in df.columns if c.lower() in ("date", "datetime", "timestamp", "time"))
    df = df.rename(columns=str.lower).rename(columns={ts_col.lower(): "ts"})
    df["ts"] = pd.to_datetime(df["ts"])
    df = df.set_index("ts")
    if "volume" not in df:
        df["volume"] = 0.0
    # Drop a trailing partial session (datasets are often snapshotted mid-day).
    last = df.index.normalize().max()
    if (df.index.normalize() == last).sum() < 300 // interval:
        df = df[df.index.normalize() < last]
    store = CandleStore(settings.data_path, settings.timezone)
    days = len(set(df.index.normalize()))
    out = store.save(symbol, interval, df, source)
    span = f"{df.index.min().date()} to {df.index.max().date()}"
    typer.echo(f"{symbol}: {len(df):,} bars, {days:,} days, {span} -> {out}")


@app.command()
def bhavcopy(start: str = "2015-01-01", end: str | None = None, symbols: SymbolsOpt = None) -> None:
    """Download NSE F&O bhavcopies (real daily option prices) into data/options_eod/. Resumable."""
    from datetime import date

    from tradingbot.data import bhavcopy as bc

    settings = get_settings()
    stop = date.fromisoformat(end) if end else date.today()
    stats = bc.download(settings, date.fromisoformat(start), stop, _symbols(symbols))
    typer.echo(f"{stats['fetched']} days fetched, {stats['missing']} weekdays without a file (holidays)")
    for sym in _symbols(symbols):
        df = bc.load(settings, sym)
        if len(df):
            typer.echo(f"{sym}: {len(df):,} rows, {df['date'].min():%Y-%m-%d} to {df['date'].max():%Y-%m-%d}")


@app.command(name="import-csv")
def import_csv(path: str, symbol: str, source: str = "csv", interval: int = 1) -> None:
    """Import OHLC candles from a CSV (columns: date, open, high, low, close[, volume])."""
    _import_csv(path, symbol, source, interval)


@app.command()
def kaggle() -> None:
    """Download ~10 years of NIFTY, BANKNIFTY and India VIX 1-minute candles from a public Kaggle dataset."""
    import os

    try:
        import kagglehub
    except ImportError as exc:
        raise typer.BadParameter("kagglehub is not installed. Run: pip install -e .[kaggle]") from exc
    settings = get_settings()
    cache = settings.data_path / "raw" / "kaggle"
    os.environ.setdefault("KAGGLEHUB_CACHE", str(cache))
    folder = kagglehub.dataset_download(KAGGLE_DATASET)
    for symbol, name in KAGGLE_FILES.items():
        _import_csv(os.path.join(folder, name), symbol, "kaggle")


@app.command()
def yahoo(interval: int = 5, symbols: SymbolsOpt = None) -> None:
    """Free real index candles from Yahoo Finance (~60 days of 5m, or 7 days of 1m)."""
    from tradingbot.data import yahoo as yahoo_data

    settings = get_settings()
    store = CandleStore(settings.data_path, settings.timezone)
    for sym in _symbols(symbols):
        df = yahoo_data.download(sym, interval)
        days = len(set(df.index.normalize()))
        typer.echo(f"{sym}: {len(df):,} bars over {days} days -> {store.save(sym, interval, df, 'yahoo')}")


@app.command()
def backtest(
    strategy: str = "orb",
    symbols: SymbolsOpt = None,
    instrument: str = "options",
    mode: Annotated[str | None, typer.Option(help="buy | sell (options only)")] = None,
    start: str | None = None,
    end: str | None = None,
    params: Annotated[str, typer.Option(help='JSON, e.g. \'{"rr": 2.5}\'')] = "{}",
) -> None:
    """Run one backtest and print the summary."""
    from tradingbot.api import ResultStore, load_frames, load_vol
    from tradingbot.backtest import engine
    from tradingbot.strategies import build

    settings = get_settings()
    syms = _symbols(symbols)
    frames, data = load_frames(settings, syms, start, end)
    vol = load_vol(settings, frames)
    p = json.loads(params)
    req = engine.BacktestRequest(syms, strategy, p, instrument, mode, start, end)  # type: ignore[arg-type]
    result = engine.run(settings, build(strategy, **p), frames, req, vol)
    saved = ResultStore(settings.data_path).save("backtest", {**result.to_dict(), "data": data})
    typer.echo(json.dumps({k: v for k, v in result.metrics.items() if not isinstance(v, dict)}, indent=2))
    typer.echo(f"skipped: {result.skipped}\nsaved as {saved['id']}")


@app.command(name="walkforward")
def walkforward_cmd(strategy: str = "orb", symbols: SymbolsOpt = None, train_days: int = 120,
                    test_days: int = 40, instrument: str = "options", mode: str | None = None) -> None:
    """Rolling optimise-then-test validation; prints the out-of-sample summary."""
    from tradingbot.api import ResultStore, load_frames, load_vol
    from tradingbot.backtest import walkforward

    settings = get_settings()
    syms = _symbols(symbols)
    frames, data = load_frames(settings, syms)
    req = walkforward.WalkForwardRequest(syms, strategy, train_days, test_days, instrument=instrument,  # type: ignore[arg-type]
                                         option_mode=mode)
    result = walkforward.run(settings, frames, req, load_vol(settings, frames))
    saved = ResultStore(settings.data_path).save("walkforward", {**result, "data": data})
    for w in result["windows"]:
        typer.echo(f"{w['test'][0]}..{w['test'][1]}  {w['params']}  oos pnl {w['test_metrics']['net_pnl']}")
    oos = {k: v for k, v in result["oos_metrics"].items() if not isinstance(v, dict)}
    typer.echo(json.dumps(oos, indent=2) + f"\nsaved as {saved['id']}")


CapitalOpt = Annotated[float | None, typer.Option(help="Override risk.capital (INR) for this run")]
RiskOpt = Annotated[float | None, typer.Option(help="Override risk.risk_per_trade_pct for this run")]
LossOpt = Annotated[float | None, typer.Option(help="Max total loss, % of capital (day and account)")]


def _with_risk(capital: float | None, risk_pct: float | None, max_loss_pct: float | None = None) -> Settings:
    settings = get_settings()
    if capital is None and risk_pct is None and max_loss_pct is None:
        return settings
    settings = settings.model_copy(deep=True)
    if capital is not None:
        settings.risk.capital = capital
    if risk_pct is not None:
        settings.risk.risk_per_trade_pct = risk_pct
    if max_loss_pct is not None:
        settings.risk.max_daily_loss_pct = max_loss_pct
        settings.risk.max_drawdown_pct = max_loss_pct
        # Open trades can all hit their stops at once, so together they must fit inside the limit.
        cap = max_loss_pct / settings.risk.max_open_positions
        settings.risk.risk_per_trade_pct = min(settings.risk.risk_per_trade_pct, cap)
    r = settings.risk
    typer.echo(f"Capital INR {r.capital:,.0f} | max loss per trade INR {r.capital * r.risk_per_trade_pct / 100:,.0f} "
               f"| daily loss limit {r.max_daily_loss_pct}% | account stop {r.max_drawdown_pct or 0}%")
    return settings


@app.command()
def live(source: str = "replay", speed: float = 1.0, replay_days: int = 1,
         capital: CapitalOpt = None, risk_pct: RiskOpt = None) -> None:
    """Run the signal bot without the dashboard. Ctrl+C to stop."""
    from tradingbot.journal import Journal
    from tradingbot.live.runner import LiveRunner

    settings = _with_risk(capital, risk_pct)

    async def main() -> None:
        runner = LiveRunner(settings, Journal(settings.data_path / "journal.db"))
        await runner.start(source, speed, replay_days)  # type: ignore[arg-type]
        try:
            while runner.running:
                await asyncio.sleep(1)
        finally:
            await runner.stop()

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        typer.echo("stopped")


@app.command()
def serve(host: str | None = None, port: int | None = None,
          capital: CapitalOpt = None, risk_pct: RiskOpt = None, max_loss_pct: LossOpt = None) -> None:
    """Start the API (and the built dashboard, if frontend/dist exists)."""
    import uvicorn

    from tradingbot.api import create_app

    settings = _with_risk(capital, risk_pct, max_loss_pct)
    uvicorn.run(create_app(settings), host=host or settings.api.host, port=port or settings.api.port)


if __name__ == "__main__":
    app()
