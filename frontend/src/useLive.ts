import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Candle, LiveEvent, LiveStatus, PaperSnapshot, Price, SignalRow } from "./types";

export interface Notice {
  id: number;
  tone: "info" | "warn";
  text: string;
}

export interface LogEntry {
  id: number;
  ts: string;
  tone: "info" | "long" | "short" | "warn";
  text: string;
}

export interface LiveState {
  connected: boolean;
  status: LiveStatus | null;
  prices: Record<string, Price>;
  candles: Record<string, Candle[]>;
  signals: SignalRow[];
  notices: Notice[];
  refreshCandles: () => void;
  freshIds: Set<number>;
  paper: PaperSnapshot | null;
  refreshPaper: () => void;
  log: LogEntry[];
}

const MAX_CANDLES = 400;

export function useLive(symbols: string[]): LiveState {
  const [connected, setConnected] = useState(false);
  const [status, setStatus] = useState<LiveStatus | null>(null);
  const [prices, setPrices] = useState<Record<string, Price>>({});
  const [candles, setCandles] = useState<Record<string, Candle[]>>({});
  const [signals, setSignals] = useState<SignalRow[]>([]);
  const [notices, setNotices] = useState<Notice[]>([]);
  const noticeId = useRef(0);
  // Signals that arrived over the socket this session (they animate in; loaded history doesn't).
  const freshIds = useRef(new Set<number>());
  // Ticks can arrive many times a second; buffer them and repaint prices at a steady rate.
  const pendingTicks = useRef<Record<string, Price>>({});
  const [paper, setPaper] = useState<PaperSnapshot | null>(null);
  const [log, setLog] = useState<LogEntry[]>([]);
  const logId = useRef(0);
  const addLog = useCallback((tone: LogEntry["tone"], text: string) => {
    const entry = { id: ++logId.current, ts: new Date().toISOString(), tone, text };
    setLog((l) => [entry, ...l].slice(0, 200));
  }, []);

  const refreshPaper = useCallback(() => {
    api.paper().then(setPaper).catch(() => undefined);
  }, []);
  useEffect(refreshPaper, [refreshPaper]);

  useEffect(() => {
    const id = window.setInterval(() => {
      const batch = pendingTicks.current;
      if (Object.keys(batch).length === 0) return;
      pendingTicks.current = {};
      setPrices((p) => ({ ...p, ...batch }));
    }, 250);
    return () => window.clearInterval(id);
  }, []);

  const notify = useCallback((tone: Notice["tone"], text: string) => {
    const id = ++noticeId.current;
    setNotices((n) => [{ id, tone, text }, ...n].slice(0, 6));
    window.setTimeout(() => setNotices((n) => n.filter((x) => x.id !== id)), 6000);
  }, []);

  const refreshCandles = useCallback(() => {
    symbols.forEach((s) =>
      api
        .candles(s, 1)
        .then((rows) => setCandles((c) => ({ ...c, [s]: rows })))
        .catch(() => undefined),
    );
  }, [symbols]);

  useEffect(() => {
    if (symbols.length) refreshCandles();
    api.signals(50).then(setSignals).catch(() => undefined);
  }, [symbols, refreshCandles]);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let retry = 0;
    let timer: number | undefined;
    let closed = false;

    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws/live`);
      ws.onopen = () => {
        retry = 0;
        setConnected(true);
      };
      ws.onclose = () => {
        setConnected(false);
        if (!closed) timer = window.setTimeout(connect, Math.min(8000, 500 * 2 ** retry++));
      };
      ws.onmessage = (msg) => {
        const event = JSON.parse(msg.data) as LiveEvent;
        switch (event.type) {
          case "status":
            setStatus((prev) => {
              if (prev && prev.running !== event.data.running) {
                addLog("info", event.data.running ? `Bot started on ${event.data.source === "kite" ? "Kite live data" : "replay"}` : "Bot stopped");
              }
              return event.data;
            });
            if (!event.data.running) refreshPaper();
            if (Object.keys(event.data.prices).length) setPrices(event.data.prices);
            break;
          case "tick":
            pendingTicks.current[event.data.symbol] = event.data;
            break;
          case "candle": {
            const { symbol, ...c } = event.data;
            setCandles((all) => {
              const prev = all[symbol] ?? [];
              const sameDay = prev.length && prev[prev.length - 1].ts.slice(0, 10) === c.ts.slice(0, 10);
              return { ...all, [symbol]: [...(sameDay ? prev : []), c].slice(-MAX_CANDLES) };
            });
            break;
          }
          case "signal":
            addLog(event.data.side === "LONG" ? "long" : "short",
              `Bought ${event.data.contract.replace(/^(BUY|SELL) /, "")} x${event.data.qty} at ${event.data.entry_value.toFixed(2)} (${event.data.reason})`);
            freshIds.current.add(event.data.id);
            setSignals((s) => [event.data, ...s]);
            refreshPaper();
            break;
          case "signal_closed":
            addLog((event.data.pnl ?? 0) >= 0 ? "long" : "short",
              `Closed ${event.data.symbol} ${event.data.side.toLowerCase()} (${event.data.status.toLowerCase()}): P&L ${(event.data.pnl ?? 0).toFixed(0)}`);
            setSignals((s) => s.map((row) => (row.id === event.data.id ? event.data : row)));
            refreshPaper();
            break;
          case "paper": {
            // Live marks: keep the order book and closed trades from the last full fetch.
            const { point, ...snap } = event.data;
            setPaper((prev) => {
              let curve = prev?.curve ?? [];
              if (point) {
                if (curve.length && curve[curve.length - 1].ts.slice(0, 10) !== point.ts.slice(0, 10)) curve = [];
                curve = curve.length && curve[curve.length - 1].ts === point.ts ? [...curve.slice(0, -1), point] : [...curve, point];
              }
              return { ...prev, ...snap, curve };
            });
            break;
          }
          case "skipped":
            addLog("warn", `${event.data.symbol} ${event.data.side.toLowerCase()} signal skipped: ${event.data.why}`);
            notify("info", `${event.data.symbol} ${event.data.side.toLowerCase()} skipped: ${event.data.why}`);
            break;
          case "error":
            addLog("warn", event.data.message);
            notify("warn", event.data.message);
            break;
        }
      };
    };

    connect();
    return () => {
      closed = true;
      window.clearTimeout(timer);
      ws?.close();
    };
  }, [notify, refreshPaper, addLog]);

  return { connected, status, prices, candles, signals, notices, refreshCandles, freshIds: freshIds.current, paper, refreshPaper, log };
}
