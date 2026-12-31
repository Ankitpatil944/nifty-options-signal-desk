"""Live signal runner: candles in, sized option suggestions out, paper traded on live prices.

The runner never places real orders. Each suggestion becomes a paper position: bought at the live
Kite option price, marked to market every few seconds, and sold at the live price when a tick
crosses the index stop or target, or at square-off. It calls the same strategy, sizing and exit
rules as the backtester, so live results can be compared with backtest expectations like for like.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import date, datetime
from typing import Any, Literal

import pandas as pd

from tradingbot import events, levels, paper
from tradingbot.backtest.fills import check_exit
from tradingbot.config import Settings
from tradingbot.data.live import Candle, KiteFeed, ReplayFeed
from tradingbot.journal import Journal
from tradingbot.news.agent import Headline, NewsAgent, as_dicts
from tradingbot.options.mapper import OptionLeg, OptionTrade
from tradingbot.positions import Position, open_position
from tradingbot.risk import RiskManager
from tradingbot.strategies import REGISTRY, Strategy
from tradingbot.strategies.base import Side, Signal
from tradingbot.telegram import Telegram, format_close, format_signal

log = logging.getLogger(__name__)

Source = Literal["kite", "replay"]
HISTORY_BARS = 1500
MARK_EVERY_S = 2.0


class LiveRunner:
    def __init__(self, settings: Settings, journal: Journal) -> None:
        self.settings = settings
        self.journal = journal
        self.telegram = Telegram(settings.secrets.telegram_bot_token, settings.secrets.telegram_chat_id,
                                 settings.telegram.enabled)
        self.risk = RiskManager(settings.risk)
        self.strategies: list[Strategy] = [
            REGISTRY[name](**cfg.params) for name, cfg in settings.strategies.items() if cfg.enabled
        ]
        self.symbols = list(settings.instruments)
        self.subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self.history: dict[str, pd.DataFrame] = {}
        self.last_price: dict[str, dict[str, Any]] = {}
        self.open: dict[int, Position] = {}
        self.leg_symbols: dict[int, list[str | None]] = {}
        self.marks: dict[int, paper.Mark] = {}
        self.curve: list[dict[str, Any]] = []
        self.source: Source | None = None
        self.started_at: datetime | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._quotes: Any = None
        self._closing: set[int] = set()
        self.level_stats: dict[str, Any] | None = None
        n = settings.news
        self.news = NewsAgent(settings.data_path, n.poll_s, n.brake, n.brake_minutes,
                              use_claude=n.use_claude) if n.enabled else None

    async def on_news(self, new: list[Headline]) -> None:
        shown = [h for h in new if h.relevant]
        if shown:
            await self.publish({"type": "news", "data": {"items": as_dicts(shown), "status": self.news.status()
                                                         if self.news else None}})
        for h in shown:
            if h.impact == "high":
                await self.telegram.send(f"📰 High-impact news ({h.direction}): {h.title}")

    async def load_levels(self) -> None:
        """Historical level-hit stats (built once from the backtest, then cached on disk)."""
        self.level_stats = await asyncio.to_thread(levels.load_or_build, self.settings)

    # ---- lifecycle -------------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return any(not t.done() for t in self._tasks)

    async def start(self, source: Source, speed: float = 1.0, replay_days: int = 1) -> None:
        if self.running:
            raise RuntimeError("runner already running")
        if source == "kite":
            feed: KiteFeed | ReplayFeed = KiteFeed(self.settings, self.symbols)
            from tradingbot.data.kite import KiteOptionQuotes
            self._quotes = await asyncio.to_thread(KiteOptionQuotes, self.settings)
        else:
            feed = ReplayFeed(self.settings, self.symbols, replay_days=replay_days, speed=speed)
            self._quotes = None
        self.history = {s: feed.warmup(s).tail(HISTORY_BARS) for s in self.symbols}
        self.source, self.started_at = source, datetime.now()
        self.open, self.leg_symbols, self.marks, self.curve = {}, {}, {}, []
        self._restore_account(source)
        self._tasks = [asyncio.create_task(self._run_feed(feed), name="feed"),
                       asyncio.create_task(self._mark_loop(), name="marks"),
                       asyncio.create_task(self.telegram.poll_commands(self._command), name="telegram")]
        await self.publish({"type": "status", "data": self.status()})
        await self.telegram.send(f"▶️ Signal bot started ({source}). Watching {', '.join(self.symbols)}.")

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks = []
        await self.publish({"type": "status", "data": self.status()})
        if self.source == "kite":
            await self._save_today()
        if self.source:
            await self.telegram.send("⏹ Signal bot stopped.")

    async def _run_feed(self, feed: KiteFeed | ReplayFeed) -> None:
        try:
            await feed.run(self._on_candle, self._on_tick)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("feed crashed")
            await self.publish({"type": "error", "data": {"message": str(exc)}})
            await self.telegram.send(f"⚠️ Feed stopped: {exc}")
        finally:
            await self.publish({"type": "status", "data": self.status(running=False)})

    def _restore_account(self, source: Source) -> None:
        """Carry the paper account across restarts: today's trades count against today's limits,
        today's open positions resume, and older ones that can no longer be tracked are closed."""
        today = date.today().isoformat()
        self.risk = RiskManager(self.settings.risk)
        self.risk.history = [self.journal.realised_before(today, source)]
        self.risk.roll(date.today())
        for row in self.journal.open_signals():
            if row["source"] == source and row["created_at"].startswith(today) and row.get("option"):
                try:
                    pos = self.open[row["id"]] = self._rebuild(row)
                    if pos.initial_stop is not None and pos.signal.stop != row["stop"]:
                        self.journal.update_stop(row["id"], pos.signal.stop, pos.initial_stop, pos.best)
                    self.leg_symbols[row["id"]] = [leg.get("tradingsymbol") for leg in row["option"]["legs"]]
                    continue
                except Exception:
                    log.exception("could not resume suggestion %s", row["id"])
            if row["source"] == source or not row["created_at"].startswith(today):
                self.journal.close(row["id"], "UNTRACKED", row["created_at"], row["entry"], row["entry_value"], 0.0)
        rows = self.journal.on_day(today, source)
        self.risk.trades_today = len(rows)
        self.risk.realised_today = sum(r["pnl"] or 0 for r in rows if r["status"] != "OPEN")
        self.risk.history.append(self.risk.realised_today)
        self.risk.open_positions = len(self.open)

    def _rebuild(self, row: dict[str, Any]) -> Position:
        o = row["option"]
        legs = [OptionLeg(leg["action"], leg["right"], float(leg["strike"]), date.fromisoformat(leg["expiry"]),
                          float(leg["premium"]), leg["priced_by"]) for leg in o["legs"]]
        trade = OptionTrade(o["structure"], o["prefix"], legs, o["iv"], o["entry_value"], o["max_loss_per_unit"],
                            o["est_value_at_stop"], o["est_value_at_target"], o.get("meta") or {})
        ts = pd.Timestamp(row["created_at"])
        sig = Signal(ts, row["symbol"], Side(row["side"]), row["entry"], row["stop"], row["target"],
                     row["strategy"], row["reason"] or "", row["confidence"] or 0.5)
        inst = self.settings.instruments[row["symbol"]]
        pos = Position(sig, "options", ts, row["entry"], inst.lot_size, trade, row["lots"],
                       [leg.premium for leg in legs], row.get("initial_stop") or row["stop"], row.get("best"))
        # Catch up on the moves made while the bot was down, so protection picks up where it was.
        hist = self.history.get(row["symbol"])
        if hist is not None:
            since = hist[hist.index >= ts]
            if len(since):
                pos.protect(float(since["high"].max()), float(since["low"].min()), self.settings.exits)
        return pos

    # ---- events ----------------------------------------------------------------------------

    async def publish(self, event: dict[str, Any]) -> None:
        for q in list(self.subscribers):
            if q.qsize() < 500:
                q.put_nowait(event)

    async def _on_tick(self, symbol: str, ts: pd.Timestamp, price: float) -> None:
        prev_close = self._prev_close(symbol, ts)
        self.last_price[symbol] = {
            "symbol": symbol, "ts": ts.isoformat(), "price": round(price, 2),
            "change_pct": round((price / prev_close - 1) * 100, 2) if prev_close else None,
        }
        await self.publish({"type": "tick", "data": self.last_price[symbol]})
        await self._exit_on_tick(symbol, ts, price)

    async def _on_candle(self, candle: Candle) -> None:
        sym = candle.symbol
        row = pd.DataFrame([candle.as_row()], index=pd.DatetimeIndex([candle.start], name="ts"))
        self.history[sym] = pd.concat([self.history[sym], row]).tail(HISTORY_BARS)
        await self.publish({"type": "candle", "data": {"symbol": sym, "ts": candle.start.isoformat(),
                                                        **{k: round(v, 2) for k, v in candle.as_row().items()}}})
        await self._track(candle)
        await self._scan(sym, candle)

    # ---- exits -----------------------------------------------------------------------------

    async def _exit_on_tick(self, symbol: str, ts: pd.Timestamp, price: float) -> None:
        """A live paper position exits on the first tick through its stop or target, at that price."""
        for sid, pos in list(self.open.items()):
            sig = pos.signal
            if sig.symbol != symbol:
                continue
            long = sig.side is Side.LONG
            if (long and price <= sig.stop) or (not long and price >= sig.stop):
                await self._close(sid, "STOP", price, ts)
            elif (long and price >= sig.target) or (not long and price <= sig.target):
                await self._close(sid, "TARGET", price, ts)
            elif ts.time() >= self.settings.session.square_off:
                await self._close(sid, "TIME", price, ts)
            elif pos.protect(price, price, self.settings.exits):
                await self._stop_moved(sid, pos)

    async def _stop_moved(self, sid: int, pos: Position) -> None:
        self.journal.update_stop(sid, pos.signal.stop, pos.initial_stop or pos.signal.stop, pos.best)
        await self.publish({"type": "stop_moved", "data": {"id": sid, "stop": pos.signal.stop}})

    async def _track(self, candle: Candle) -> None:
        """Candle-level backstop for the same rules (catches anything ticks missed, e.g. in replay)."""
        for sid, pos in list(self.open.items()):
            if pos.signal.symbol != candle.symbol:
                continue
            hit = check_exit(pos.signal.side, pos.signal.stop, pos.signal.target,
                             candle.open, candle.high, candle.low)
            if hit is None and candle.start.time() >= self.settings.session.square_off:
                hit = ("TIME", candle.close)
            if hit is not None:
                await self._close(sid, hit[0], hit[1], candle.start)
            elif pos.protect(candle.high, candle.low, self.settings.exits):
                await self._stop_moved(sid, pos)

    async def _close(self, sid: int, reason: str, spot: float, ts: pd.Timestamp) -> None:
        if sid in self._closing or sid not in self.open:
            return
        self._closing.add(sid)
        try:
            pos = self.open[sid]
            reason = pos.exit_reason(reason)
            prices, priced_by = await self._leg_prices(sid, pos, spot, ts)
            exit_value = sum(leg.sign * px for leg, px in zip(pos.option.legs, prices, strict=True)) \
                if pos.option else pos.value_at(spot, ts)
            cost = pos.costs(self.settings, prices)
            pnl = round((exit_value - pos.entry_value) * pos.qty - cost.total, 2)
            self.journal.close(sid, reason, ts.isoformat(), round(spot, 2), round(exit_value, 2), pnl,
                               [{"price": round(p, 2), "priced_by": priced_by} for p in prices],
                               round(cost.total, 2))
            self.risk.on_close(pnl)
            self.open.pop(sid, None)
            self.marks.pop(sid, None)
            row = self.journal.get(sid) or {}
            await self.publish({"type": "signal_closed", "data": row})
            await self.publish({"type": "paper", "data": self.paper_snapshot(full=False)})
            await self.telegram.send(format_close(row))
        finally:
            self._closing.discard(sid)

    async def close_manual(self, sid: int) -> dict[str, Any]:
        """Sell a paper position now, at the live option price (the dashboard's Close button)."""
        pos = self.open.get(sid)
        if pos is None:
            raise KeyError(sid)
        spot = self.last_price.get(pos.signal.symbol, {}).get("price") or pos.entry_spot
        now = pd.Timestamp.now(tz=self.settings.timezone)
        ts = now if self.source == "kite" else self._feed_time() or now
        await self._close(sid, "MANUAL", float(spot), ts)
        return self.journal.get(sid) or {}

    # ---- new suggestions -------------------------------------------------------------------

    async def _scan(self, sym: str, candle: Candle) -> None:
        s = self.settings.session
        t = candle.start.time()
        if not (s.entry_start <= t < s.entry_end):
            return
        df = self.history[sym]
        for strategy in self.strategies:
            if any(p.signal.symbol == sym and p.signal.strategy == strategy.name for p in self.open.values()):
                continue
            prepared = strategy.prepare(df)
            signal = strategy.check(prepared, len(prepared) - 1, sym)
            if signal is None:
                continue
            why_not = events.skip_reason(candle.start.date()) if self.settings.session.skip_events else None
            if not why_not and self.news and (headline := self.news.braking()):
                why_not = f"news brake: paused after \"{headline}\""
            if why_not:
                await self.publish({"type": "skipped", "data": {**signal.to_dict(), "why": why_not}})
                continue
            ts = candle.start + pd.Timedelta(minutes=self.settings.candle_interval)
            spot = self.last_price.get(sym, {}).get("price") or signal.entry
            pos = await asyncio.to_thread(open_position, signal, ts, spot, self.settings, "options",
                                          self._quote_fn(), self._expiries(sym))
            decision = self.risk.evaluate(ts.date(), pos.loss_per_lot_at_stop())
            if not decision.allowed:
                await self.publish({"type": "skipped", "data": {**signal.to_dict(), "why": decision.reason}})
                continue
            # A paper account can't buy more than its cash covers, whatever the risk budget allows.
            pos.lots = 1
            per_lot = paper.invested(pos)
            cash = self.paper_snapshot(full=False)["account"]["cash"]
            affordable = int(cash // per_lot) if per_lot > 0 else decision.lots
            if affordable < 1:
                why = f"not enough cash: 1 lot costs ₹{per_lot:,.0f}, ₹{cash:,.0f} available"
                await self.publish({"type": "skipped", "data": {**signal.to_dict(), "why": why}})
                continue
            pos.lots = min(decision.lots, affordable)
            self.risk.on_open()
            await self._emit(strategy, pos)

    async def _emit(self, strategy: Strategy, pos: Position) -> None:
        sig, opt = pos.signal, pos.option
        assert opt is not None
        symbols = [self._quotes.tradingsymbol(opt.prefix, leg.expiry, leg.strike, leg.right) if self._quotes else None
                   for leg in opt.legs]
        option = opt.to_dict()
        for leg, ts_name in zip(option["legs"], symbols, strict=True):
            leg["tradingsymbol"] = ts_name
        row = {
            "created_at": pos.entry_ts.isoformat(), "source": self.source or "replay",
            "symbol": sig.symbol, "strategy": sig.strategy, "side": str(sig.side),
            "entry": round(pos.entry_spot, 2), "stop": sig.stop, "target": sig.target, "reason": sig.reason,
            "confidence": sig.confidence, "contract": opt.describe(), "structure": opt.structure,
            "lots": pos.lots, "qty": pos.qty, "entry_value": round(opt.entry_value, 2),
            "value_at_stop": round(opt.est_value_at_stop, 2), "value_at_target": round(opt.est_value_at_target, 2),
            "option": option,
        }
        sid = self.journal.add(row)
        self.open[sid] = pos
        self.leg_symbols[sid] = symbols
        saved = self.journal.get(sid) or row
        await self.publish({"type": "signal", "data": saved})
        await self.publish({"type": "paper", "data": self.paper_snapshot(full=False)})
        await self.telegram.send(format_signal({
            **row, "strategy_label": strategy.label, "max_loss": opt.max_loss_per_unit,
            "risk_inr": pos.loss_per_lot_at_stop() * pos.lots, "priced_by": opt.legs[0].priced_by,
        }))

    # ---- marking to market -----------------------------------------------------------------

    async def _leg_prices(self, sid: int, pos: Position, spot: float, ts: pd.Timestamp) -> tuple[list[float], str]:
        """Live option prices for a position's legs, falling back to the model if any quote is missing."""
        names = self.leg_symbols.get(sid) or []
        if self._quotes is not None and names and all(names):
            try:
                ltp = await asyncio.to_thread(self._quotes.ltp, names)
                if all(n in ltp for n in names):
                    return [ltp[n] for n in names], "market"
            except Exception:
                log.warning("option quote failed for %s", names)
        return pos.leg_prices_at(spot, ts), "model"

    async def _mark_loop(self) -> None:
        while True:
            await asyncio.sleep(MARK_EVERY_S)
            try:
                await self._mark_all()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("marking positions failed")

    async def _mark_all(self) -> None:
        now = pd.Timestamp.now(tz=self.settings.timezone)
        ts = now if self.source == "kite" else self._feed_time() or now
        names = sorted({n for sid in self.open for n in (self.leg_symbols.get(sid) or []) if n})
        ltp: dict[str, float] = {}
        if self._quotes is not None and names:
            with contextlib.suppress(Exception):
                ltp = await asyncio.to_thread(self._quotes.ltp, names)
        for sid, pos in list(self.open.items()):
            spot = self.last_price.get(pos.signal.symbol, {}).get("price") or pos.entry_spot
            legs = self.leg_symbols.get(sid) or []
            if legs and all(n in ltp for n in legs if n) and all(legs):
                prices, priced_by = [ltp[n] for n in legs], "market"
            else:
                prices, priced_by = pos.leg_prices_at(spot, ts), "model"
            value = sum(leg.sign * px for leg, px in zip(pos.option.legs, prices, strict=True)) if pos.option else 0.0
            self.marks[sid] = paper.Mark(prices, value, spot, priced_by, ts.isoformat())
        snap = self.paper_snapshot(full=False)
        self._add_curve_point(ts, snap["account"]["equity"])
        snap["point"] = self.curve[-1] if self.curve else None
        await self.publish({"type": "paper", "data": snap})

    def _feed_time(self) -> pd.Timestamp | None:
        stamps = [pd.Timestamp(p["ts"]) for p in self.last_price.values()]
        return max(stamps) if stamps else None

    def _add_curve_point(self, ts: pd.Timestamp, equity: float) -> None:
        minute = ts.floor("min").isoformat()
        if self.curve and self.curve[-1]["ts"][:10] != minute[:10]:
            self.curve = []
        point = {"ts": minute, "equity": round(equity, 2)}
        if self.curve and self.curve[-1]["ts"] == minute:
            self.curve[-1] = point
        else:
            self.curve.append(point)

    def paper_snapshot(self, full: bool = True) -> dict[str, Any]:
        source = self.source or "kite"
        day = (self._feed_time() if self.source == "replay" else None) or pd.Timestamp.now(tz=self.settings.timezone)
        today = day.date().isoformat()
        rows = self.journal.on_day(today, source)
        views = []
        for sid, pos in self.open.items():
            mark = self.marks.get(sid)
            view = paper.position_view(sid, pos, mark, self.leg_symbols.get(sid) or [])
            try:
                view["levels"] = levels.for_position(pos, view["spot"], view["ltp"], day, self.level_stats)
            except Exception:
                log.exception("levels failed for %s", sid)
                view["levels"] = []
            views.append(view)
        out: dict[str, Any] = {
            "source": source, "day": today, "running": self.running,
            "account": paper.account(self.settings.risk.capital, self.journal.realised_before(today, source),
                                     rows, views),
            "positions": views,
        }
        if full:
            out["orders"] = paper.orders(rows)
            out["closed"] = [r for r in reversed(rows) if r["status"] != "OPEN"]
            out["curve"] = self.curve
        return out

    async def _save_today(self) -> None:
        from tradingbot.data.kite import save_recent

        try:
            lines = await asyncio.to_thread(save_recent, self.settings, [*self.symbols, "INDIAVIX"], 1)
            log.info("saved today's candles: %s", "; ".join(lines))
        except Exception:
            log.exception("could not save today's candles (run `tradingbot download --days 1`)")

    # ---- helpers ---------------------------------------------------------------------------

    def _quote_fn(self) -> Any:
        if self._quotes is None:
            return None
        quotes = self._quotes

        def fetch(prefix: str, expiry: date, strike: float, right: str) -> float | None:
            symbol = quotes.tradingsymbol(prefix, expiry, strike, right)
            if not symbol:
                return None
            try:
                return quotes.ltp([symbol]).get(symbol)
            except Exception:  # quote failures fall back to the model price
                log.warning("quote failed for %s", symbol)
                return None
        return fetch

    def _expiries(self, sym: str) -> list[date] | None:
        if self._quotes is None:
            return None
        return self._quotes.expiries(self.settings.instruments[sym].option_prefix) or None

    def _prev_close(self, symbol: str, ts: pd.Timestamp) -> float | None:
        df = self.history.get(symbol)
        if df is None or df.empty:
            return None
        earlier = df[df.index < ts.normalize()]
        return float(earlier["close"].iat[-1]) if len(earlier) else None

    def status(self, running: bool | None = None) -> dict[str, Any]:
        return {
            "running": self.running if running is None else running,
            "source": self.source,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "symbols": self.symbols,
            "strategies": [s.name for s in self.strategies],
            "prices": self.last_price,
            "risk": self.risk.snapshot(),
            "open_signals": len(self.open),
            "telegram": self.telegram.enabled,
            "option_mode": self.settings.options.mode,
        }

    async def _command(self, cmd: str) -> str:
        if cmd == "/pause":
            self.risk.paused = True
            await self.publish({"type": "status", "data": self.status()})
            return "⏸ Paused. No new suggestions until /resume."
        if cmd == "/resume":
            self.risk.paused = False
            await self.publish({"type": "status", "data": self.status()})
            return "▶️ Resumed."
        if cmd == "/pnl":
            a = self.paper_snapshot(full=False)["account"]
            return (f"Paper account ₹{a['equity']:,.0f} · today ₹{a['day_pnl']:,.0f} "
                    f"(realised ₹{a['realised_today']:,.0f}, open ₹{a['unrealised']:,.0f})")
        if cmd == "/open":
            if not self.open:
                return "No open positions."
            return "\n".join(f"#{sid} {p.signal.symbol} {p.signal.side} · {p.option.describe() if p.option else ''}"
                             for sid, p in self.open.items())
        if cmd == "/status":
            prices = ", ".join(f"{s} {v['price']:,.1f}" for s, v in self.last_price.items()) or "no ticks yet"
            state = "paused" if self.risk.paused else "running"
            return f"Bot {state} ({self.source}). {prices}. Open: {len(self.open)}."
        return "Commands: /status /open /pnl /pause /resume"
