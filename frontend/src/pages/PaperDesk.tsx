import { AnimatePresence, animate, motion, useMotionValue, useTransform } from "framer-motion";
import { ArrowDownRight, ArrowUpRight, Briefcase, Play, Square } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Area, AreaChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, inr, num, time } from "../api";
import { Panel } from "../components/ui";
import type { Candle, EquityTick, Meta, PaperOrder, PaperPosition, SignalRow } from "../types";
import type { LiveState } from "../useLive";

const EXIT_LABEL: Record<string, string> = { TARGET: "Target hit", STOP: "Stop hit", TIME: "Time exit", UNTRACKED: "Untracked", ENTRY: "Entry" };

/** Rupee value that eases to each new number instead of jumping. */
function Money({ value, sign = false }: { value: number; sign?: boolean }) {
  const mv = useMotionValue(value);
  const text = useTransform(mv, (v) => inr(v, { sign }));
  useEffect(() => {
    const controls = animate(mv, value, { duration: 0.6, ease: "easeOut" });
    return () => controls.stop();
  }, [mv, value]);
  return <motion.span>{text}</motion.span>;
}

/** Briefly tints a cell green or red when its value moves, like a broker terminal. */
function Flash({ value, children }: { value: number; children: React.ReactNode }) {
  const prev = useRef(value);
  const [dir, setDir] = useState<"up" | "down" | null>(null);
  useEffect(() => {
    if (value !== prev.current) {
      setDir(value > prev.current ? "up" : "down");
      prev.current = value;
      const t = window.setTimeout(() => setDir(null), 700);
      return () => window.clearTimeout(t);
    }
  }, [value]);
  return <span className={`flash ${dir ?? ""}`}>{children}</span>;
}

function Signed({ value, pct }: { value: number; pct?: number | null }) {
  const tone = value > 0 ? "pos" : value < 0 ? "neg" : "";
  return (
    <span className={tone}>
      {inr(value, { sign: true })}
      {pct !== undefined && pct !== null && <span className="pct"> {pct > 0 ? "+" : ""}{num(pct)}%</span>}
    </span>
  );
}

/** Index position between the stop (left) and the target (right), with the entry marked. */
function StopTargetBar({ p }: { p: PaperPosition }) {
  const clamp = (x: number | null) => Math.max(0, Math.min(1, x ?? 0));
  const now = clamp(p.progress);
  const entry = clamp(p.entry_progress);
  const winning = now >= entry;
  return (
    <div className="st-bar" title={`Stop ${num(p.stop, 1)} · entry ${num(p.entry_spot, 1)} · target ${num(p.target, 1)}`}>
      <div className="st-track">
        <motion.div
          className={`st-fill ${winning ? "pos" : "neg"}`}
          initial={false}
          animate={{ left: `${Math.min(entry, now) * 100}%`, width: `${Math.abs(now - entry) * 100}%` }}
          transition={{ duration: 0.4 }}
        />
        <span className="st-entry" style={{ left: `${entry * 100}%` }} />
        <motion.span className="st-now" initial={false} animate={{ left: `${now * 100}%` }} transition={{ duration: 0.4 }} />
      </div>
      <div className="st-labels">
        <span>SL {num(p.stop, 0)}</span>
        <span>{num(p.spot, 1)}</span>
        <span>TGT {num(p.target, 0)}</span>
      </div>
    </div>
  );
}

function EquityToday({ data, base }: { data: EquityTick[]; base: number }) {
  const last = data.length ? data[data.length - 1].equity : base;
  const color = last >= base ? "#38d3ae" : "#ff6b7d";
  if (data.length < 2) {
    return <div className="chart-empty">The curve starts drawing once the bot is running.</div>;
  }
  return (
    <ResponsiveContainer width="100%" height="100%">
      <AreaChart data={data} margin={{ top: 8, right: 4, bottom: 0, left: 0 }}>
        <defs>
          <linearGradient id="eq-today" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity={0.28} />
            <stop offset="100%" stopColor={color} stopOpacity={0} />
          </linearGradient>
        </defs>
        <XAxis dataKey="ts" tickFormatter={time} stroke="#5b6580" fontSize={11} tickLine={false} axisLine={false} minTickGap={40} />
        <YAxis domain={["dataMin - 200", "dataMax + 200"]} hide />
        <ReferenceLine y={base} stroke="#5b6580" strokeDasharray="3 4" />
        <Tooltip
          cursor={{ stroke: "#5b6580", strokeDasharray: "3 3" }}
          content={({ active, payload }) =>
            active && payload?.length ? (
              <div className="tip">
                <span>{time((payload[0].payload as EquityTick).ts)}</span>
                <strong>{inr((payload[0].payload as EquityTick).equity)}</strong>
              </div>
            ) : null
          }
        />
        <Area type="monotone" dataKey="equity" stroke={color} strokeWidth={1.75} fill="url(#eq-today)" isAnimationActive={false} />
      </AreaChart>
    </ResponsiveContainer>
  );
}

interface RangeState {
  hi: number;
  lo: number;
  width: number;
  tone: "wait" | "long" | "short" | "off";
  text: string;
}

/** Re-derives today's opening range from the candles so the desk can say why it is (not) trading. */
function orbState(candles: Candle[], minutes: number, maxPct: number): RangeState | null {
  if (!candles.length) return null;
  const day = candles[candles.length - 1].ts.slice(0, 10);
  const today = candles.filter((c) => c.ts.slice(0, 10) === day);
  const mins = (c: Candle) => Number(c.ts.slice(11, 13)) * 60 + Number(c.ts.slice(14, 16)) - (9 * 60 + 15);
  const inRange = today.filter((c) => mins(c) < minutes);
  if (!inRange.length) return null;
  const hi = Math.max(...inRange.map((c) => c.high));
  const lo = Math.min(...inRange.map((c) => c.low));
  const width = (hi - lo) / lo;
  const after = today.filter((c) => mins(c) >= minutes);
  if (!after.length) return { hi, lo, width, tone: "wait", text: `Range still forming until ${minutes} minutes after the open.` };
  const brk = after.find((c) => c.close > hi || c.close < lo);
  if (width > maxPct) {
    return { hi, lo, width, tone: "off", text: `Range is ${num(width * 100)}% wide, above the ${num(maxPct * 100)}% limit. No trade today.` };
  }
  if (brk) {
    const long = brk.close > hi;
    return { hi, lo, width, tone: long ? "long" : "short", text: `Broke ${long ? "above" : "below"} the range at ${time(brk.ts)}.` };
  }
  return { hi, lo, width, tone: "wait", text: `Waiting for a 5-minute close above ${num(hi, 0)} or below ${num(lo, 0)}.` };
}

export function PaperDesk({ meta, live }: { meta: Meta; live: LiveState }) {
  const { paper, status, prices, candles } = live;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const running = status?.running ?? false;
  const acct = paper?.account;
  const positions = paper?.positions ?? [];
  const orders = paper?.orders ?? [];
  const closed = paper?.closed ?? [];

  const orb = meta.strategies.find((s) => s.name === "orb");
  const orbParams = orb?.default_params ?? {};
  const ranges = useMemo(
    () =>
      Object.fromEntries(
        meta.symbols.map((s) => [s, orbState(candles[s] ?? [], orbParams.range_minutes ?? 45, orbParams.max_range_pct ?? 0.008)]),
      ),
    [candles, meta.symbols, orbParams.range_minutes, orbParams.max_range_pct],
  );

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

  const deployedPct = acct && acct.equity > 0 ? Math.min(100, (acct.invested / acct.equity) * 100) : 0;
  const lossLimit = status?.risk.daily_loss_limit ?? 0;
  const lossUsed = acct && lossLimit ? Math.min(100, (Math.max(0, -acct.day_pnl) / lossLimit) * 100) : 0;
  const isLive = running && status?.source === "kite";

  return (
    <>
      <header className="page-head">
        <div>
          <div className="eyebrow">
            <span className={`live-chip ${isLive ? "on" : running ? "replay" : ""}`}>
              <span className="pulse" />
              {isLive ? "Live · Kite" : running ? "Replay" : "Stopped"}
            </span>
            <span className="faint">Paper account · no real orders are sent</span>
          </div>
          <h1>Paper trading</h1>
        </div>
        <div className="controls">
          {!running ? (
            <button key="start" className="btn primary" onClick={start} disabled={busy}>
              <Play size={16} /> Start paper trading
            </button>
          ) : (
            <button key="stop" className="btn danger" onClick={() => act(api.stop)} disabled={busy}>
              <Square size={14} /> Stop and save the day
            </button>
          )}
        </div>
      </header>

      {error && <div className="error-box" style={{ marginBottom: 20 }}>{error}</div>}

      <section className="kpis">
        <div className="kpi hero">
          <span className="kpi-label">Account value</span>
          <span className="kpi-value">{acct ? <Money value={acct.equity} /> : "–"}</span>
          <span className="kpi-sub">
            {acct ? <Signed value={acct.total_pnl} pct={acct.capital ? (acct.total_pnl / acct.capital) * 100 : null} /> : "–"}
            <span className="faint"> since start ({inr(acct?.capital)})</span>
          </span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Today's P&L</span>
          <span className={`kpi-value ${acct && acct.day_pnl > 0 ? "pos" : acct && acct.day_pnl < 0 ? "neg" : ""}`}>
            {acct ? <Money value={acct.day_pnl} sign /> : "–"}
          </span>
          <span className="kpi-sub faint">
            Booked {inr(acct?.realised_today ?? 0, { sign: true })} · Open {inr(acct?.unrealised ?? 0, { sign: true })}
          </span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Available cash</span>
          <span className="kpi-value">{acct ? <Money value={acct.cash} /> : "–"}</span>
          <div className="kpi-meter" title={`${num(deployedPct, 0)}% of the account is in open positions`}>
            <motion.div initial={false} animate={{ width: `${deployedPct}%` }} />
          </div>
          <span className="kpi-sub faint">{inr(acct?.invested ?? 0)} in positions</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Trades today</span>
          <span className="kpi-value">
            {acct?.trades_today ?? 0}
            <span className="kpi-of"> / {status?.risk.max_trades_per_day ?? meta.risk.max_trades_per_day}</span>
          </span>
          <span className="kpi-sub faint">
            {acct?.wins_today ?? 0} won of {acct?.closed_today ?? 0} closed
          </span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Daily loss limit</span>
          <span className="kpi-value">{inr(lossLimit || (meta.risk.capital * meta.risk.max_daily_loss_pct) / 100)}</span>
          <div className="kpi-meter">
            <motion.div initial={false} animate={{ width: `${lossUsed}%` }} style={{ background: lossUsed > 75 ? "var(--short)" : "var(--marigold)" }} />
          </div>
          <span className="kpi-sub faint" title={`Risk per trade ${inr(status?.risk.risk_per_trade)}`}>{num(lossUsed, 0)}% used today</span>
        </div>
      </section>

      <div className="paper-grid">
        <div className="paper-main">
          <Panel title="Open positions" aside={`${positions.length} open`}>
            {positions.length === 0 ? (
              <div className="empty compact">
                <Briefcase size={26} color="#5b6580" />
                <h3>No open positions</h3>
                <p>
                  The bot buys an at-the-money call or put when an index closes outside its first {orbParams.range_minutes ?? 45} minutes'
                  range, between {meta.session.entry_start} and {meta.session.entry_end}. Positions close at the stop, the target, or {meta.session.square_off}.
                </p>
              </div>
            ) : (
              <div className="table-wrap">
                <table className="positions">
                  <thead>
                    <tr>
                      <th>Instrument</th>
                      <th className="r">Qty</th>
                      <th className="r">Avg</th>
                      <th className="r">LTP</th>
                      <th className="r">P&L</th>
                      <th>Index: stop to target</th>
                    </tr>
                  </thead>
                  <tbody>
                    <AnimatePresence initial={false}>
                      {positions.map((p) => (
                        <motion.tr key={p.id} layout initial={{ opacity: 0, y: -6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }}>
                          <td>
                            <div className="inst">
                              <span className={`side-dot ${p.side === "LONG" ? "long" : "short"}`}>
                                {p.side === "LONG" ? <ArrowUpRight size={14} /> : <ArrowDownRight size={14} />}
                              </span>
                              <div>
                                <strong>{p.legs[0]?.tradingsymbol ?? p.contract.replace(/^(BUY|SELL) /, "")}</strong>
                                <span className="faint">
                                  {p.symbol} {p.side === "LONG" ? "bullish" : "bearish"} · bought {time(p.opened_at)}
                                  {p.priced_by === "model" && <span className="tag gold mini">model price</span>}
                                </span>
                              </div>
                            </div>
                          </td>
                          <td className="r">
                            {p.qty}
                            <span className="faint block">{p.lots} lot{p.lots > 1 ? "s" : ""}</span>
                          </td>
                          <td className="r">{num(p.avg)}</td>
                          <td className="r strong">
                            <Flash value={p.ltp}>{num(p.ltp)}</Flash>
                          </td>
                          <td className="r strong">
                            <Signed value={p.pnl} pct={p.pnl_pct} />
                          </td>
                          <td>
                            <StopTargetBar p={p} />
                          </td>
                        </motion.tr>
                      ))}
                    </AnimatePresence>
                  </tbody>
                </table>
              </div>
            )}
          </Panel>

          <Panel title="Closed today" aside={closed.length ? `${closed.length} trade${closed.length > 1 ? "s" : ""}` : undefined}>
            {closed.length === 0 ? (
              <p className="muted">No closed trades yet today.</p>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Instrument</th>
                      <th>Exit</th>
                      <th className="r">Bought</th>
                      <th className="r">Sold</th>
                      <th className="r">Qty</th>
                      <th className="r" title="After brokerage, STT and exchange charges">Net P&L</th>
                    </tr>
                  </thead>
                  <tbody>
                    {closed.map((r: SignalRow & { exit_legs?: { price: number }[] | null }) => (
                      <tr key={r.id}>
                        <td>
                          <strong>{(r.option?.legs?.[0] as { tradingsymbol?: string } | undefined)?.tradingsymbol ?? r.contract.replace(/^(BUY|SELL) /, "")}</strong>
                          <span className="faint block">
                            {time(r.created_at)} to {r.exit_at ? time(r.exit_at) : "–"}
                          </span>
                        </td>
                        <td>
                          <span className={`tag ${r.status === "TARGET" ? "long" : r.status === "STOP" ? "short" : ""}`}>{EXIT_LABEL[r.status] ?? r.status}</span>
                        </td>
                        <td className="r">{num(r.entry_value)}</td>
                        <td className="r">{num(r.exit_value)}</td>
                        <td className="r">{r.qty}</td>
                        <td className="r strong">
                          <Signed value={r.pnl ?? 0} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>

          <Panel title="Order book" aside="Simulated fills at live option prices">
            {orders.length === 0 ? (
              <p className="muted">Orders appear here as the bot buys and sells.</p>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th>Type</th>
                      <th>Instrument</th>
                      <th className="r">Qty</th>
                      <th className="r">Price</th>
                      <th>Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {orders.map((o: PaperOrder) => (
                      <tr key={o.id}>
                        <td className="muted">{time(o.ts)}</td>
                        <td>
                          <span className={`tag ${o.action === "BUY" ? "long" : "short"}`}>{o.action}</span>
                        </td>
                        <td>
                          <strong>{o.instrument}</strong>
                        </td>
                        <td className="r">{o.qty}</td>
                        <td className="r">
                          {num(o.price)}
                          {o.priced_by === "model" && <span className="faint"> (model)</span>}
                        </td>
                        <td className="muted">{EXIT_LABEL[o.kind] ?? o.kind}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        </div>

        <aside className="paper-side">
          <Panel title="Equity today" aside={acct ? <Signed value={acct.day_pnl} /> : undefined}>
            <div className="chart-sm">
              <EquityToday data={paper?.curve ?? []} base={acct?.start_of_day ?? meta.risk.capital} />
            </div>
          </Panel>

          <Panel title="Market" aside="Opening range breakout watch">
            <div className="watch">
              {meta.symbols.map((sym) => {
                const p = prices[sym];
                const r = ranges[sym];
                const up = (p?.change_pct ?? 0) >= 0;
                return (
                  <div key={sym} className="watch-row">
                    <div className="watch-top">
                      <span className="index-name">{sym === "NIFTY" ? "Nifty 50" : "Nifty Bank"}</span>
                      <span className="watch-price">
                        <Flash value={p?.price ?? 0}>{p ? num(p.price, 2) : "–"}</Flash>
                      </span>
                      {p?.change_pct !== null && p?.change_pct !== undefined && (
                        <span className={up ? "pos" : "neg"}>
                          {up ? "+" : ""}
                          {num(p.change_pct)}%
                        </span>
                      )}
                    </div>
                    {r && (
                      <>
                        <div className="watch-range">
                          <span>Range {num(r.lo, 0)} to {num(r.hi, 0)}</span>
                          <span className={r.width > (orbParams.max_range_pct ?? 0.008) ? "neg" : "muted"}>{num(r.width * 100)}% wide</span>
                        </div>
                        <p className={`watch-note ${r.tone}`}>{r.text}</p>
                      </>
                    )}
                  </div>
                );
              })}
            </div>
          </Panel>

          <Panel title="Strategy in use">
            <h3 className="strat-name">{orb?.label ?? "Opening range breakout"}</h3>
            <ol className="rules">
              <li>Mark the high and low of the first <b>{orbParams.range_minutes ?? 45} minutes</b> (09:15 onwards).</li>
              <li>Skip the day if that range is wider than <b>{num((orbParams.max_range_pct ?? 0.008) * 100)}%</b>.</li>
              <li>First 5-minute close above the high: <b className="pos">buy ATM call</b>. Below the low: <b className="neg">buy ATM put</b>.</li>
              <li>Stop at the other side of the range; target <b>{orbParams.rr ?? 3}× the risk</b>.</li>
              <li>New trades {meta.session.entry_start} to {meta.session.entry_end}; everything closes by {meta.session.square_off}.</li>
            </ol>
            <p className="faint small">
              Size: as many lots as keep the stop loss within {meta.risk.risk_per_trade_pct}% of the account, at most {meta.risk.max_trades_per_day} trades a day.
            </p>
          </Panel>
        </aside>
      </div>
    </>
  );
}
