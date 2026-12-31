import {
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useMemo, useRef, useState } from "react";
import { num } from "../api";
import type { Candle } from "../types";

export const C = {
  bg: "#131722",
  grid: "#1c202b",
  line: "#2a2e39",
  text: "#868993",
  up: "#089981",
  down: "#f23645",
  accent: "#2962ff",
  amber: "#f0a719",
};

const IST_OFFSET = 19800; // seconds; the chart renders UTC, so shift timestamps to show IST clock times
const SESSION_OPEN_MIN = 9 * 60 + 15;

export interface Bar {
  time: UTCTimestamp;
  open: number;
  high: number;
  low: number;
  close: number;
}

export interface PriceLineSpec {
  price: number;
  color: string;
  title: string;
  dashed?: boolean;
}

export interface MarkerSpec {
  ts: string;
  side: "LONG" | "SHORT";
  kind: "entry" | "exit";
  text: string;
  win?: boolean;
}

export const toTime = (iso: string) => (Math.floor(Date.parse(iso) / 1000) + IST_OFFSET) as UTCTimestamp;

/** Bucket start for an `interval`-minute bar, anchored to the 09:15 open like the exchange's own bars. */
function bucket(t: number, interval: number): UTCTimestamp {
  const day = t - (t % 86400);
  const mins = Math.floor((t % 86400) / 60);
  const start = SESSION_OPEN_MIN + Math.floor((mins - SESSION_OPEN_MIN) / interval) * interval;
  return (day + start * 60) as UTCTimestamp;
}

export function aggregate(candles: Candle[], interval: number): Bar[] {
  const out: Bar[] = [];
  for (const c of candles) {
    const t = bucket(toTime(c.ts), interval);
    const last = out[out.length - 1];
    if (last && last.time === t) {
      last.high = Math.max(last.high, c.high);
      last.low = Math.min(last.low, c.low);
      last.close = c.close;
    } else {
      out.push({ time: t, open: c.open, high: c.high, low: c.low, close: c.close });
    }
  }
  return out;
}

function ema(bars: Bar[], period: number) {
  const k = 2 / (period + 1);
  let prev: number | null = null;
  return bars.map((b) => {
    prev = prev === null ? b.close : b.close * k + prev * (1 - k);
    return { time: b.time, value: prev };
  });
}

interface Props {
  title: string;
  candles: Candle[];
  interval: number;
  live?: { ts: string; price: number } | null;
  lines?: PriceLineSpec[];
  markers?: MarkerSpec[];
  showEma?: boolean;
}

export function TvChart({ title, candles, interval, live, lines = [], markers = [], showEma = true }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const candleSeries = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const emaSeries = useRef<ISeriesApi<"Line"> | null>(null);
  const priceLines = useRef<IPriceLine[]>([]);
  const lastBar = useRef<Bar | null>(null);
  const [hover, setHover] = useState<Bar | null>(null);
  const [lastShown, setLastShown] = useState<Bar | null>(null);

  const bars = useMemo(() => aggregate(candles, interval), [candles, interval]);

  // Create once.
  useEffect(() => {
    if (!host.current) return;
    const c = createChart(host.current, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: C.bg },
        textColor: C.text,
        fontSize: 11,
        fontFamily: '-apple-system, BlinkMacSystemFont, "Trebuchet MS", Roboto, Ubuntu, sans-serif',
      },
      grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: "#5d606b", width: 1, style: LineStyle.Dashed, labelBackgroundColor: "#363a45" },
        horzLine: { color: "#5d606b", width: 1, style: LineStyle.Dashed, labelBackgroundColor: "#363a45" },
      },
      rightPriceScale: { borderColor: C.line, scaleMargins: { top: 0.12, bottom: 0.08 } },
      timeScale: { borderColor: C.line, timeVisible: true, secondsVisible: false, rightOffset: 8, barSpacing: 7 },
      localization: { priceFormatter: (p: number) => num(p, 2) },
    });
    candleSeries.current = c.addCandlestickSeries({
      upColor: C.up,
      downColor: C.down,
      borderVisible: false,
      wickUpColor: C.up,
      wickDownColor: C.down,
      priceLineColor: C.text,
    });
    emaSeries.current = c.addLineSeries({
      color: C.accent,
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });
    c.subscribeCrosshairMove((param) => {
      const d = param.seriesData.get(candleSeries.current!) as Bar | undefined;
      setHover(d && "open" in d ? d : null);
    });
    chart.current = c;
    return () => {
      c.remove();
      chart.current = null;
    };
  }, []);

  // History.
  useEffect(() => {
    const s = candleSeries.current;
    if (!s) return;
    s.setData(bars);
    lastBar.current = bars.length ? { ...bars[bars.length - 1] } : null;
    setLastShown(lastBar.current);
    emaSeries.current?.setData(showEma ? ema(bars, 20) : []);
  }, [bars, showEma]);

  // Reset the view when the instrument or timeframe changes.
  useEffect(() => {
    const ts = chart.current?.timeScale();
    if (!ts || !bars.length) return;
    ts.setVisibleLogicalRange({ from: Math.max(0, bars.length - 120), to: bars.length + 8 });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [title, interval, bars.length > 0]);

  // Live tick: grow the forming bar, or open a new one.
  useEffect(() => {
    const s = candleSeries.current;
    if (!s || !live || !lastBar.current) return;
    const t = bucket(toTime(live.ts), interval);
    const last = lastBar.current;
    if (t < last.time) return;
    const next: Bar =
      t === last.time
        ? { ...last, high: Math.max(last.high, live.price), low: Math.min(last.low, live.price), close: live.price }
        : { time: t, open: last.close, high: Math.max(last.close, live.price), low: Math.min(last.close, live.price), close: live.price };
    s.update(next);
    lastBar.current = next;
    setLastShown(next);
  }, [live, interval]);

  // Price lines (opening range, entry/stop/target).
  useEffect(() => {
    const s = candleSeries.current;
    if (!s) return;
    priceLines.current.forEach((l) => s.removePriceLine(l));
    priceLines.current = lines.map((l) =>
      s.createPriceLine({
        price: l.price,
        color: l.color,
        lineWidth: 1,
        lineStyle: l.dashed ? LineStyle.Dashed : LineStyle.Solid,
        axisLabelVisible: true,
        title: l.title,
      }),
    );
  }, [lines]);

  // Trade markers, snapped to the bar they happened in.
  useEffect(() => {
    const s = candleSeries.current;
    if (!s) return;
    const m: SeriesMarker<Time>[] = markers
      .map((mk) => {
        const time = bucket(toTime(mk.ts), interval);
        if (mk.kind === "entry") {
          const long = mk.side === "LONG";
          return { time, position: long ? "belowBar" : "aboveBar", color: long ? C.up : C.down, shape: long ? "arrowUp" : "arrowDown", text: mk.text } as SeriesMarker<Time>;
        }
        return { time, position: "aboveBar", color: mk.win ? C.up : C.down, shape: "circle", text: mk.text } as SeriesMarker<Time>;
      })
      .sort((a, b) => (a.time as number) - (b.time as number));
    s.setMarkers(m);
  }, [markers, interval]);

  const shown = hover ?? lastShown;
  const prev = shown ? bars.find((_b, i) => bars[i + 1]?.time === shown.time) : undefined;
  const ref = prev?.close ?? shown?.open;
  const chg = shown && ref ? shown.close - ref : 0;
  const up = chg >= 0;
  const emaNow = useMemo(() => {
    if (!showEma || !bars.length) return null;
    const e = ema(bars, 20);
    const at = shown ? e.find((p) => p.time === shown.time) : undefined;
    return (at ?? e[e.length - 1]).value;
  }, [bars, shown, showEma]);

  return (
    <div className="tv-chart">
      <div className="tv-legend">
        <div className="tv-legend-row">
          <strong>{title}</strong>
          <span className="faint">· {interval >= 60 ? `${interval / 60}h` : `${interval}m`} · NSE</span>
          {shown && (
            <span className={`ohlc ${up ? "pos" : "neg"}`}>
              <span><i>O</i>{num(shown.open)}</span>
              <span><i>H</i>{num(shown.high)}</span>
              <span><i>L</i>{num(shown.low)}</span>
              <span><i>C</i>{num(shown.close)}</span>
              <span>
                {up ? "+" : ""}
                {num(chg)} ({up ? "+" : ""}
                {ref ? num((chg / ref) * 100) : "0.00"}%)
              </span>
            </span>
          )}
        </div>
        {emaNow !== null && (
          <div className="tv-legend-row study">
            <span>EMA 20</span>
            <span style={{ color: C.accent }}>{num(emaNow)}</span>
          </div>
        )}
      </div>
      <div ref={host} className="tv-canvas" />
    </div>
  );
}

/** Account equity against the day's starting balance: green above, red below. */
export function EquityLine({ data, base }: { data: { ts: string; equity: number }[]; base: number }) {
  const host = useRef<HTMLDivElement>(null);
  const series = useRef<ISeriesApi<"Baseline"> | null>(null);
  const chart = useRef<IChartApi | null>(null);

  useEffect(() => {
    if (!host.current) return;
    const c = createChart(host.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: C.bg }, textColor: C.text, fontSize: 11 },
      grid: { vertLines: { visible: false }, horzLines: { color: C.grid } },
      rightPriceScale: { borderColor: C.line },
      timeScale: { borderColor: C.line, timeVisible: true, secondsVisible: false },
      crosshair: { mode: CrosshairMode.Magnet },
      localization: { priceFormatter: (p: number) => `₹${Math.round(p).toLocaleString("en-IN")}` },
    });
    series.current = c.addBaselineSeries({
      baseValue: { type: "price", price: base },
      topLineColor: C.up,
      topFillColor1: "rgba(8,153,129,0.28)",
      topFillColor2: "rgba(8,153,129,0.02)",
      bottomLineColor: C.down,
      bottomFillColor1: "rgba(242,54,69,0.02)",
      bottomFillColor2: "rgba(242,54,69,0.28)",
      lineWidth: 2,
      priceLineVisible: false,
    });
    chart.current = c;
    return () => c.remove();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    series.current?.applyOptions({ baseValue: { type: "price", price: base } });
    const seen = new Set<number>();
    const pts = data
      .map((d) => ({ time: toTime(d.ts), value: d.equity }))
      .filter((p) => (seen.has(p.time) ? false : (seen.add(p.time), true)))
      .sort((a, b) => a.time - b.time);
    series.current?.setData(pts);
    chart.current?.timeScale().fitContent();
  }, [data, base]);

  return <div ref={host} className="tv-canvas" />;
}
