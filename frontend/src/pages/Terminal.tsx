import { animate, useMotionValue, useTransform, motion } from "framer-motion";
import { Play, Square } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, inr, num, time } from "../api";
import { C, EquityLine, TvChart, type MarkerSpec, type PriceLineSpec } from "../components/TvChart";
import type { Candle, LevelTable, Meta, NewsItem, NewsStatus, PaperOrder, PaperPosition, SignalRow } from "../types";
import type { LiveState, LogEntry } from "../useLive";

const NAMES: Record<string, string> = { NIFTY: "NIFTY 50", BANKNIFTY: "NIFTY BANK" };
const INTERVALS = [5, 15, 60] as const;
const EXIT: Record<string, string> = { TARGET: "Target", STOP: "Stop loss", TIME: "Time exit", MANUAL: "Closed by you", TRAIL: "Profit lock", UNTRACKED: "Untracked", ENTRY: "Entry" };
type Tab = "positions" | "orders" | "trades" | "equity" | "activity" | "news";

const bare = (contract: string) => contract.replace(/^(BUY|SELL) /, "");
const legSymbol = (r: SignalRow) => (r.option?.legs?.[0] as { tradingsymbol?: string } | undefined)?.tradingsymbol ?? bare(r.contract);

function Money({ value, sign = false }: { value: number; sign?: boolean }) {
  const mv = useMotionValue(value);
  const text = useTransform(mv, (v) => inr(v, { sign }));
  useEffect(() => {
    const c = animate(mv, value, { duration: 0.5, ease: "easeOut" });
    return () => c.stop();
  }, [mv, value]);
  return <motion.span>{text}</motion.span>;
}

/** Tints a number green or red for a moment when it ticks, like a quote board. */
function Tick({ value, children }: { value: number; children: React.ReactNode }) {
  const prev = useRef(value);
  const [dir, setDir] = useState<"" | "up" | "down">("");
  useEffect(() => {
    if (value === prev.current) return;
    setDir(value > prev.current ? "up" : "down");
    prev.current = value;
    const t = window.setTimeout(() => setDir(""), 600);
    return () => window.clearTimeout(t);
  }, [value]);
  return <span className={`tick ${dir}`}>{children}</span>;
}

function Pnl({ value, pct }: { value: number; pct?: number | null }) {
  return (
    <span className={value > 0 ? "pos" : value < 0 ? "neg" : ""}>
      {inr(value, { sign: true })}
      {pct !== undefined && pct !== null && (
        <span className="sub-pct">
          {" "}
          {pct > 0 ? "+" : ""}
          {num(pct)}%
        </span>
      )}
    </span>
  );
}

function useClock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const t = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(t);
  }, []);
  return now.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour12: false });
}

interface Range {
  hi: number;
  lo: number;
  width: number;
  state: "forming" | "waiting" | "long" | "short" | "wide";
  note: string;
}

/** Today's opening range, re-derived from the candles so the desk can explain what the strategy sees. */
function openingRange(candles: Candle[], minutes: number, maxPct: number): Range | null {
  if (!candles.length) return null;
  const day = candles[candles.length - 1].ts.slice(0, 10);
  const today = candles.filter((c) => c.ts.slice(0, 10) === day);
  // Timestamps carry the +05:30 offset, so the clock time in the string is already IST.
  const mins = (c: Candle) => Number(c.ts.slice(11, 13)) * 60 + Number(c.ts.slice(14, 16)) - 555;
  const inside = today.filter((c) => mins(c) < minutes);
  if (!inside.length) return null;
  const hi = Math.max(...inside.map((c) => c.high));
  const lo = Math.min(...inside.map((c) => c.low));
  const width = (hi - lo) / lo;
  const after = today.filter((c) => mins(c) >= minutes);
  const endMin = 555 + minutes;
  const end = `${String(Math.floor(endMin / 60)).padStart(2, "0")}:${String(endMin % 60).padStart(2, "0")}`;
  if (!after.length) return { hi, lo, width, state: "forming", note: `Range forms until ${end}` };
  if (width > maxPct) return { hi, lo, width, state: "wide", note: `${num(width * 100)}% wide, over the ${num(maxPct * 100)}% limit. No trade today` };
  const brk = after.find((c) => c.close > hi || c.close < lo);
  if (brk) {
    const long = brk.close > hi;
    return { hi, lo, width, state: long ? "long" : "short", note: `Broke ${long ? "above" : "below"} at ${time(brk.ts)}` };
  }
  return { hi, lo, width, state: "waiting", note: `Waiting for a close above ${num(hi, 0)} or below ${num(lo, 0)}` };
}

export function Terminal({ meta, live }: { meta: Meta; live: LiveState }) {
  const { paper, status, prices, candles: liveCandles, signals, log } = live;
  const [symbol, setSymbol] = useState(meta.symbols[0] ?? "NIFTY");
  const [interval, setIntervalMin] = useState<number>(5);
  const [showEma, setShowEma] = useState(true);
  const [showRange, setShowRange] = useState(true);
  const [tab, setTab] = useState<Tab>("positions");
  const [history, setHistory] = useState<Record<string, Candle[]>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [levelTable, setLevelTable] = useState<LevelTable | null>(null);
  const [news, setNews] = useState<{ status: NewsStatus | null; items: NewsItem[] }>({ status: null, items: [] });

  // Headlines refresh every minute (the agent itself polls the feeds every 2 minutes).
  useEffect(() => {
    let off = false;
    const load = () => api.news().then((n) => !off && setNews(n)).catch(() => undefined);
    load();
    const t = window.setInterval(load, 60_000);
    return () => {
      off = true;
      window.clearInterval(t);
    };
  }, []);
  const toggleBrake = async () => {
    if (!news.status) return;
    try {
      const status = await api.newsBrake(!news.status.brake);
      setNews((n) => ({ ...n, status }));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  // Historical level stats are built once on the server (about 30s the first time); poll until ready.
  useEffect(() => {
    let off = false;
    let timer: number | undefined;
    const load = () =>
      api
        .levels()
        .then((t) => {
          if (off) return;
          setLevelTable(t);
          if (!t.ready) timer = window.setTimeout(load, 5000);
        })
        .catch(() => !off && (timer = window.setTimeout(load, 5000)));
    load();
    return () => {
      off = true;
      window.clearTimeout(timer);
    };
  }, []);
  const clock = useClock();

  const running = status?.running ?? false;
  const isLive = running && status?.source === "kite";
  const acct = paper?.account;
  const positions = paper?.positions ?? [];
  const orders = paper?.orders ?? [];
  const closed = paper?.closed ?? [];
  const orb = meta.strategies.find((s) => s.name === "orb");
  const orbP = orb?.default_params ?? {};

  const closePosition = async (p: PaperPosition) => {
    const name = p.legs[0]?.tradingsymbol ?? bare(p.contract);
    const pnl = p.pnl == null ? "" : ` (now ${p.pnl >= 0 ? "+" : "-"}₹${Math.abs(Math.round(p.pnl)).toLocaleString("en-IN")})`;
    if (!window.confirm(`Sell ${p.qty} ${name} at the live price${pnl}?`)) return;
    setError(null);
    try {
      await api.closePosition(p.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    live.refreshPaper();
  };

  // A few days of history for context, refreshed when the bot starts or the symbol changes.
  useEffect(() => {
    let off = false;
    api
      .candles(symbol, 5)
      .then((rows) => !off && setHistory((h) => ({ ...h, [symbol]: rows })))
      .catch(() => undefined);
    return () => {
      off = true;
    };
  }, [symbol, running]);

  const series = useMemo(() => {
    const merged = new Map<string, Candle>();
    for (const c of history[symbol] ?? []) merged.set(c.ts, c);
    for (const c of liveCandles[symbol] ?? []) merged.set(c.ts, c);
    return [...merged.values()].sort((a, b) => a.ts.localeCompare(b.ts));
  }, [history, liveCandles, symbol]);

  const ranges = useMemo(() => {
    const out: Record<string, Range | null> = {};
    for (const s of meta.symbols) {
      const src = s === symbol ? series : [...(history[s] ?? []), ...(liveCandles[s] ?? [])];
      out[s] = openingRange(src, orbP.range_minutes ?? 45, orbP.max_range_pct ?? 0.008);
    }
    return out;
  }, [meta.symbols, symbol, series, history, liveCandles, orbP.range_minutes, orbP.max_range_pct]);
  const range = ranges[symbol];

  const symPositions = positions.filter((p) => p.symbol === symbol);
  const lines = useMemo<PriceLineSpec[]>(() => {
    const out: PriceLineSpec[] = [];
    if (showRange && range && range.state !== "forming") {
      out.push({ price: range.hi, color: C.amber, title: "OR high", dashed: true });
      out.push({ price: range.lo, color: C.amber, title: "OR low", dashed: true });
    }
    for (const p of symPositions) {
      out.push({ price: p.entry_spot, color: "#b2b5be", title: `Entry #${p.id}` });
      const locked = p.initial_stop != null && p.stop !== p.initial_stop;
      out.push({ price: p.stop, color: locked ? C.amber : C.down, title: locked ? "SL · profit lock" : "SL", dashed: true });
      out.push({ price: p.target, color: C.up, title: "TGT", dashed: true });
      for (const lv of p.levels ?? []) {
        if (lv.reached || lv.r >= 3 || lv.chance == null) continue;
        out.push({ price: lv.index, color: "rgba(34,171,148,0.55)", title: `+${lv.r}R · ${Math.round(lv.chance * 100)}%`, dashed: true });
      }
    }
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showRange, range?.hi, range?.lo, range?.state, JSON.stringify(symPositions.map((p) => [p.id, p.stop, p.target, (p.levels ?? []).map((l) => [l.r, l.reached, l.chance == null ? null : Math.round(l.chance * 100)])]))]);

  const markers = useMemo<MarkerSpec[]>(() => {
    const src = status?.source ?? "kite";
    const out: MarkerSpec[] = [];
    for (const r of signals) {
      if (r.symbol !== symbol || r.source !== src) continue;
      out.push({ ts: r.created_at, side: r.side, kind: "entry", text: r.side === "LONG" ? "Buy CE" : "Buy PE" });
      if (r.exit_at && r.status !== "OPEN") out.push({ ts: r.exit_at, side: r.side, kind: "exit", text: EXIT[r.status] ?? r.status, win: (r.pnl ?? 0) > 0 });
    }
    return out;
  }, [signals, symbol, status?.source]);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const start = () =>
    act(async () => {
      await api.start(meta.kite_configured ? "kite" : "replay", 0.5, 1);
      live.refreshCandles();
      live.refreshPaper();
    });

  const lossLimit = status?.risk.daily_loss_limit ?? (meta.risk.capital * meta.risk.max_daily_loss_pct) / 100;
  const lossUsed = acct && lossLimit ? Math.min(100, (Math.max(0, -acct.day_pnl) / lossLimit) * 100) : 0;
  const deployed = acct && acct.equity > 0 ? Math.min(100, (acct.invested / acct.equity) * 100) : 0;
  const price = prices[symbol];
  const tabs: { id: Tab; label: string; count?: number }[] = [
    { id: "positions", label: "Positions", count: positions.length },
    { id: "orders", label: "Orders", count: orders.length },
    { id: "trades", label: "Closed trades", count: closed.length },
    { id: "equity", label: "Equity" },
    { id: "activity", label: "Activity", count: log.length },
    { id: "news", label: "News", count: news.items.filter((n) => n.impact === "high").length },
  ];

  return (
    <div className="term">
      {/* ---- top toolbar ---- */}
      <header className="term-bar">
        <div className="sym-block">
          <span className="sym-name">{NAMES[symbol] ?? symbol}</span>
          <span className="sym-ex">NSE · Index</span>
        </div>
        {price && (
          <div className="sym-quote">
            <Tick value={price.price}>{num(price.price)}</Tick>
            {price.change_pct !== null && (
              <span className={price.change_pct >= 0 ? "pos" : "neg"}>
                {price.change_pct >= 0 ? "+" : ""}
                {num(price.change_pct)}%
              </span>
            )}
          </div>
        )}
        <span className="bar-sep" />
        <div className="bar-group" role="group" aria-label="Timeframe">
          {INTERVALS.map((iv) => (
            <button key={iv} className="bar-btn" aria-pressed={interval === iv} onClick={() => setIntervalMin(iv)}>
              {iv >= 60 ? `${iv / 60}h` : `${iv}m`}
            </button>
          ))}
        </div>
        <span className="bar-sep" />
        <div className="bar-group" role="group" aria-label="Indicators">
          <button className="bar-btn" aria-pressed={showEma} onClick={() => setShowEma((v) => !v)}>
            EMA 20
          </button>
          <button className="bar-btn" aria-pressed={showRange} onClick={() => setShowRange((v) => !v)}>
            Opening range
          </button>
        </div>
        <div className="bar-spacer" />
        <span className={`state-chip ${isLive ? "live" : running ? "replay" : ""}`}>
          <span className="pip" />
          {isLive ? "Live" : running ? "Replay" : "Offline"}
        </span>
        <span className="clock">{clock} IST</span>
        {running ? (
          <button key="stop" className="bar-btn danger" onClick={() => act(api.stop)} disabled={busy}>
            <Square size={12} /> Stop
          </button>
        ) : (
          <button key="start" className="bar-btn primary" onClick={start} disabled={busy}>
            <Play size={12} /> Start paper trading
          </button>
        )}
      </header>
      {error && <div className="term-error">{error}</div>}

      <div className="term-body">
        {/* ---- chart + bottom panel ---- */}
        <section className="term-center">
          <div className="term-chart">
            <TvChart
              title={NAMES[symbol] ?? symbol}
              candles={series}
              interval={interval}
              live={price ? { ts: price.ts, price: price.price } : null}
              lines={lines}
              markers={markers}
              showEma={showEma}
            />
          </div>

          <div className="term-bottom">
            <nav className="tabs" role="tablist">
              {tabs.map((t) => (
                <button key={t.id} role="tab" aria-selected={tab === t.id} className="tab" onClick={() => setTab(t.id)}>
                  {t.label}
                  {t.count ? <span className="count">{t.count}</span> : null}
                  {tab === t.id && <motion.span layoutId="tab-ink" className="tab-ink" transition={{ type: "spring", stiffness: 600, damping: 45 }} />}
                </button>
              ))}
              <div className="bar-spacer" />
              <span className="tabs-note">Paper account · simulated fills at live option prices</span>
            </nav>
            <div className="tab-body">
              {tab === "positions" && <Positions rows={positions} onPick={setSymbol} onClose={closePosition} />}
              {tab === "orders" && <Orders rows={orders} />}
              {tab === "trades" && <Closed rows={closed} />}
              {tab === "equity" && (
                <div className="equity-pane">
                  {(paper?.curve?.length ?? 0) > 1 ? (
                    <EquityLine data={paper?.curve ?? []} base={acct?.start_of_day ?? meta.risk.capital} />
                  ) : (
                    <Empty text="The equity curve draws while the bot is running." />
                  )}
                </div>
              )}
              {tab === "activity" && <Activity rows={log} />}
              {tab === "news" && <News items={news.items} status={news.status} onToggle={toggleBrake} />}
            </div>
          </div>
        </section>

        {/* ---- right rail ---- */}
        <aside className="term-side">
          <section className="widget">
            <header className="widget-head">
              <span>Watchlist</span>
            </header>
            <table className="watch-table">
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th className="r">Last</th>
                  <th className="r">Chg</th>
                  <th className="r">Chg%</th>
                </tr>
              </thead>
              <tbody>
                {meta.symbols.map((s) => {
                  const p = prices[s];
                  const last = p?.price ?? history[s]?.[history[s].length - 1]?.close;
                  const pct = p?.change_pct ?? null;
                  const abs = last !== undefined && pct !== null ? last - last / (1 + pct / 100) : null;
                  const tone = pct === null ? "" : pct >= 0 ? "pos" : "neg";
                  return (
                    <tr key={s} className={s === symbol ? "sel" : ""} onClick={() => setSymbol(s)}>
                      <td>
                        <span className={`wl-dot ${tone}`} />
                        {s}
                      </td>
                      <td className="r">{last !== undefined ? <Tick value={last}>{num(last)}</Tick> : "–"}</td>
                      <td className={`r ${tone}`}>{abs !== null ? `${abs >= 0 ? "+" : ""}${num(abs)}` : "–"}</td>
                      <td className={`r ${tone}`}>{pct !== null ? `${pct >= 0 ? "+" : ""}${num(pct)}%` : "–"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </section>

          <LevelsWidget symbol={symbol} position={symPositions[0]} table={levelTable} />

          <section className="widget">
            <header className="widget-head">
              <span>Paper account</span>
              <span className="faint">{inr(acct?.capital ?? meta.risk.capital)} start</span>
            </header>
            <div className="acct-big">
              <span className="acct-equity">{acct ? <Money value={acct.equity} /> : "–"}</span>
              {acct && <Pnl value={acct.total_pnl} pct={acct.capital ? (acct.total_pnl / acct.capital) * 100 : null} />}
            </div>
            <dl className="acct-grid">
              <div>
                <dt>Today</dt>
                <dd>{acct ? <Pnl value={acct.day_pnl} /> : "–"}</dd>
              </div>
              <div>
                <dt>Open P&L</dt>
                <dd>{acct ? <Pnl value={acct.unrealised} /> : "–"}</dd>
              </div>
              <div>
                <dt>Booked</dt>
                <dd>{acct ? <Pnl value={acct.realised_today} /> : "–"}</dd>
              </div>
              <div>
                <dt>Cash</dt>
                <dd>{inr(acct?.cash)}</dd>
              </div>
            </dl>
            <Meter label="Capital deployed" value={deployed} text={inr(acct?.invested ?? 0)} color={C.accent} />
            <Meter label="Daily loss limit" value={lossUsed} text={`${num(lossUsed, 0)}% of ${inr(lossLimit)}`} color={lossUsed > 75 ? C.down : C.amber} />
            <div className="acct-foot">
              <span>
                Trades {acct?.trades_today ?? 0}/{status?.risk.max_trades_per_day ?? meta.risk.max_trades_per_day}
              </span>
              <span>
                Won {acct?.wins_today ?? 0}/{acct?.closed_today ?? 0}
              </span>
              <span>Risk/trade {inr(status?.risk.risk_per_trade ?? (meta.risk.capital * meta.risk.risk_per_trade_pct) / 100)}</span>
            </div>
          </section>

          <section className="widget">
            <header className="widget-head">
              <span>Strategy · {orb?.label ?? "Opening range breakout"}</span>
            </header>
            {meta.symbols.map((s) => {
              const r = ranges[s];
              return (
                <div key={s} className={`orb-row ${s === symbol ? "sel" : ""}`} onClick={() => setSymbol(s)}>
                  <div className="orb-top">
                    <span>{s}</span>
                    <span className={`orb-state ${r?.state ?? ""}`}>
                      {r ? { forming: "Forming", waiting: "Armed", long: "Long", short: "Short", wide: "Sitting out" }[r.state] : "No data"}
                    </span>
                  </div>
                  {r && (
                    <>
                      <div className="orb-range">
                        <span>{num(r.lo, 0)}</span>
                        <span className="orb-bar">
                          <span style={{ width: `${Math.min(100, (r.width / (orbP.max_range_pct ?? 0.008)) * 100)}%` }} className={r.state === "wide" ? "over" : ""} />
                        </span>
                        <span>{num(r.hi, 0)}</span>
                      </div>
                      <p className="orb-note">{r.note}</p>
                    </>
                  )}
                </div>
              );
            })}
            <ul className="orb-rules">
              <li>Range: first {orbP.range_minutes ?? 45} min, max {num((orbP.max_range_pct ?? 0.008) * 100)}% wide</li>
              <li>5m close above: buy ATM CE · below: buy ATM PE</li>
              <li>Stop: far side of range · target {orbP.rr ?? 3}× risk</li>
              <li>
                Entries {meta.session.entry_start}–{meta.session.entry_end} · flat by {meta.session.square_off}
              </li>
            </ul>
          </section>
        </aside>
      </div>
    </div>
  );
}

function Meter({ label, value, text, color }: { label: string; value: number; text: string; color: string }) {
  return (
    <div className="meter-row">
      <div className="meter-head">
        <span>{label}</span>
        <span>{text}</span>
      </div>
      <div className="meter-track">
        <motion.div initial={false} animate={{ width: `${value}%` }} style={{ background: color }} />
      </div>
    </div>
  );
}

function LevelsWidget({ symbol, position, table }: { symbol: string; position?: PaperPosition; table: LevelTable | null }) {
  const hist = table?.symbols?.[symbol];
  const pct = (c: number | null | undefined) => (c == null ? "–" : c >= 0.995 ? "✓" : `${Math.round(c * 100)}%`);
  return (
    <section className="widget">
      <header className="widget-head">
        <span>Profit levels</span>
        <span className="faint">{position ? `#${position.id} · live` : hist ? `${hist.n.toLocaleString("en-IN")} past trades` : ""}</span>
      </header>
      {position?.levels?.length ? (
        <>
          <table className="lv-table">
            <thead>
              <tr>
                <th>Level</th>
                <th className="r">{symbol}</th>
                <th className="r">Option ≈</th>
                <th className="r">P&L ≈</th>
                <th className="r">Chance</th>
              </tr>
            </thead>
            <tbody>
              {position.levels.map((l) => (
                <tr key={l.r} className={l.reached ? "hit" : ""}>
                  <td>+{l.r}R</td>
                  <td className="r">{num(l.index, 0)}</td>
                  <td className="r">{num(l.option)}</td>
                  <td className={`r ${l.pnl >= 0 ? "pos" : "neg"}`}>{inr(l.pnl, { sign: true })}</td>
                  <td className="r">
                    <span className="lv-chance">
                      <span className="lv-bar" style={{ width: `${Math.round((l.chance ?? 0) * 100)}%` }} />
                      <b>{l.reached ? "hit" : pct(l.chance)}</b>
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="lv-note">
            Chance the index gets there before the stop or 15:10, from past trades that had come as far as this one. 1R = {num(Math.abs(position.entry_spot - (position.initial_stop ?? position.stop)), 0)} pts. Book with Close when a level is enough for you.
          </p>
        </>
      ) : hist ? (
        <>
          <table className="lv-table">
            <thead>
              <tr>
                <th>After a breakout, index moves</th>
                <th className="r">Chance</th>
              </tr>
            </thead>
            <tbody>
              {hist.levels.map((l) => (
                <tr key={l.r}>
                  <td>+{l.r}× the risk</td>
                  <td className="r">
                    <span className="lv-chance">
                      <span className="lv-bar" style={{ width: `${Math.round((l.chance ?? 0) * 100)}%` }} />
                      <b>{pct(l.chance)}</b>
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="lv-note">
            {symbol} ORB trades {table?.first?.slice(0, 4)}–{table?.last?.slice(0, 4)}. Once a trade is open this shows its price, option value and P&L at each level, with live odds.
          </p>
        </>
      ) : (
        <p className="lv-note">Working out level odds from the backtest…</p>
      )}
    </section>
  );
}

function Empty({ text }: { text: string }) {
  return <div className="tab-empty">{text}</div>;
}

function Positions({ rows, onPick, onClose }: { rows: PaperPosition[]; onPick: (s: string) => void; onClose: (p: PaperPosition) => void }) {
  if (!rows.length) return <Empty text="No open positions. The bot buys an ATM call or put when an index breaks out of its opening range." />;
  return (
    <table className="grid-table">
      <thead>
        <tr>
          <th>Instrument</th>
          <th>Side</th>
          <th className="r">Qty</th>
          <th className="r">Avg</th>
          <th className="r">LTP</th>
          <th className="r">P&L</th>
          <th>Index vs stop / target</th>
          <th className="r">Opened</th>
          <th />
        </tr>
      </thead>
      <tbody>
        {rows.map((p) => {
          const clamp = (x: number | null) => Math.max(0, Math.min(1, x ?? 0));
          const now = clamp(p.progress);
          const entry = clamp(p.entry_progress);
          return (
            <tr key={p.id} onClick={() => onPick(p.symbol)}>
              <td className="strong">
                {p.legs[0]?.tradingsymbol ?? bare(p.contract)}
                {p.priced_by === "model" && <span className="mini-tag">model</span>}
              </td>
              <td className={p.side === "LONG" ? "pos" : "neg"}>{p.side === "LONG" ? "Long CE" : "Long PE"}</td>
              <td className="r">
                {p.qty} <span className="faint">({p.lots}L)</span>
              </td>
              <td className="r">{num(p.avg)}</td>
              <td className="r strong">
                <Tick value={p.ltp}>{num(p.ltp)}</Tick>
              </td>
              <td className="r strong">
                <Pnl value={p.pnl} pct={p.pnl_pct} />
              </td>
              <td>
                <div className="pbar" title={`SL ${num(p.stop, 1)} · entry ${num(p.entry_spot, 1)} · TGT ${num(p.target, 1)}`}>
                  <span className="pbar-lbl neg">{num(p.stop, 0)}</span>
                  <span className="pbar-track">
                    <span className={`pbar-fill ${now >= entry ? "up" : "down"}`} style={{ left: `${Math.min(entry, now) * 100}%`, width: `${Math.abs(now - entry) * 100}%` }} />
                    <span className="pbar-entry" style={{ left: `${entry * 100}%` }} />
                    <span className="pbar-now" style={{ left: `${now * 100}%` }} />
                  </span>
                  <span className="pbar-lbl pos">{num(p.target, 0)}</span>
                </div>
              </td>
              <td className="r faint">{time(p.opened_at)}</td>
              <td className="r">
                <button
                  className="exit-btn"
                  title="Sell now at the live option price"
                  onClick={(e) => {
                    e.stopPropagation();
                    onClose(p);
                  }}
                >
                  Close
                </button>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function Orders({ rows }: { rows: PaperOrder[] }) {
  if (!rows.length) return <Empty text="No orders today." />;
  return (
    <table className="grid-table">
      <thead>
        <tr>
          <th>Time</th>
          <th>Type</th>
          <th>Instrument</th>
          <th className="r">Qty</th>
          <th className="r">Price</th>
          <th>Status</th>
          <th>Reason</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((o) => (
          <tr key={o.id}>
            <td className="faint">{time(o.ts)}</td>
            <td>
              <span className={`side-tag ${o.action === "BUY" ? "buy" : "sell"}`}>{o.action}</span>
            </td>
            <td className="strong">{o.instrument}</td>
            <td className="r">{o.qty}</td>
            <td className="r">
              {num(o.price)}
              {o.priced_by === "model" && <span className="mini-tag">model</span>}
            </td>
            <td className="pos">Filled</td>
            <td className="faint">{EXIT[o.kind] ?? o.kind}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Closed({ rows }: { rows: SignalRow[] }) {
  if (!rows.length) return <Empty text="No closed trades today." />;
  return (
    <table className="grid-table">
      <thead>
        <tr>
          <th>Instrument</th>
          <th>Side</th>
          <th className="r">Qty</th>
          <th className="r">Buy</th>
          <th className="r">Sell</th>
          <th>Exit</th>
          <th className="r">Held</th>
          <th className="r">Net P&L</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.id}>
            <td className="strong">{legSymbol(r)}</td>
            <td className={r.side === "LONG" ? "pos" : "neg"}>{r.side === "LONG" ? "Long CE" : "Long PE"}</td>
            <td className="r">{r.qty}</td>
            <td className="r">{num(r.entry_value)}</td>
            <td className="r">{num(r.exit_value)}</td>
            <td>{EXIT[r.status] ?? r.status}</td>
            <td className="r faint">
              {time(r.created_at)}–{r.exit_at ? time(r.exit_at) : ""}
            </td>
            <td className="r strong">
              <Pnl value={r.pnl ?? 0} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function News({ items, status, onToggle }: { items: NewsItem[]; status: NewsStatus | null; onToggle: () => void }) {
  if (!status) return <Empty text="News agent is off (news.enabled in settings.yaml)." />;
  const ago = (iso: string) => {
    const m = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 60000));
    return m < 60 ? `${m}m` : m < 1440 ? `${Math.round(m / 60)}h` : `${Math.round(m / 1440)}d`;
  };
  return (
    <div className="news">
      <div className="news-bar">
        <span className="faint">
          Read by {status.reader === "claude" ? `Claude (${status.model})` : "keywords"} · {status.feeds.length} feeds
          {status.last_poll ? ` · checked ${ago(status.last_poll)} ago` : ""}
          {Object.keys(status.feed_errors).length ? ` · ${Object.keys(status.feed_errors).length} feed down` : ""}
        </span>
        {status.braking && <span className="news-braking">Paused: {status.braking}</span>}
        <label className="news-switch" title={`Pause new entries for ${status.brake_minutes} min after a fresh high-impact headline`}>
          <input type="checkbox" checked={status.brake} onChange={onToggle} />
          <span>News brake {status.brake ? "on" : "off"}</span>
        </label>
      </div>
      {status.reader === "keywords" && status.claude_error && (
        <p className="news-note">Claude isn't connected, so headlines are judged by keywords (cautious, but cruder). Sign in with `ant auth login` to switch.</p>
      )}
      {!items.length ? (
        <Empty text="No market-moving headlines yet." />
      ) : (
        <ul className="news-list">
          {items.map((n) => (
            <li key={n.id} className={`imp-${n.impact}`}>
              <span className={`news-imp ${n.impact}`}>{n.impact}</span>
              <span className={`news-dir ${n.direction}`}>{n.direction === "bullish" ? "▲" : n.direction === "bearish" ? "▼" : "•"}</span>
              <a href={n.url} target="_blank" rel="noreferrer" title={n.reason}>
                {n.title}
              </a>
              <span className="faint news-meta">
                {n.source} · {ago(n.published)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Activity({ rows }: { rows: LogEntry[] }) {
  if (!rows.length) return <Empty text="Signals, fills, exits and skipped trades are logged here as they happen." />;
  return (
    <ul className="activity">
      {rows.map((r) => (
        <li key={r.id}>
          <span className="faint">{time(r.ts)}</span>
          <span className={`act-dot ${r.tone}`} />
          <span>{r.text}</span>
        </li>
      ))}
    </ul>
  );
}
