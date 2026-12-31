export type Side = "LONG" | "SHORT";

export interface StrategyMeta {
  name: string;
  label: string;
  description: string;
  default_params: Record<string, number>;
  param_grid: Record<string, number[]>;
  enabled_live: boolean;
}

export interface Dataset {
  source: string;
  symbol: string;
  interval: number;
  rows: number;
  start: string | null;
  end: string | null;
}

export interface Meta {
  symbols: string[];
  strategies: StrategyMeta[];
  datasets: Dataset[];
  session: Record<string, string>;
  risk: Record<string, number>;
  options: { mode: "buy" | "sell" } & Record<string, unknown>;
  kite_configured: boolean;
  telegram_configured: boolean;
}

export interface Price {
  symbol: string;
  ts: string;
  price: number;
  change_pct: number | null;
}

export interface RiskSnapshot {
  day: string | null;
  realised_today: number;
  daily_loss_limit: number;
  trades_today: number;
  max_trades_per_day: number;
  open_positions: number;
  paused: boolean;
  risk_per_trade: number;
  equity: number;
}

export interface NewsItem {
  id: string;
  source: string;
  title: string;
  url: string;
  published: string;
  seen: string;
  relevant: boolean;
  impact: "low" | "medium" | "high";
  direction: "bullish" | "bearish" | "neutral";
  index: string;
  reason: string;
  by: string;
}

export interface NewsStatus {
  reader: "claude" | "keywords";
  model: string | null;
  claude_error: string | null;
  brake: boolean;
  brake_minutes: number;
  braking: string | null;
  brake_until: string | null;
  last_poll: string | null;
  feed_errors: Record<string, string>;
  feeds: string[];
}

export interface LiveStatus {
  running: boolean;
  source: "kite" | "replay" | null;
  started_at: string | null;
  symbols: string[];
  strategies: string[];
  prices: Record<string, Price>;
  risk: RiskSnapshot;
  open_signals: number;
  telegram: boolean;
  option_mode: "buy" | "sell";
}

export interface OptionLeg {
  action: "BUY" | "SELL";
  right: "CE" | "PE";
  strike: number;
  expiry: string;
  premium: number;
  priced_by: "market" | "model";
}

export interface SignalRow {
  id: number;
  created_at: string;
  source: string;
  symbol: string;
  strategy: string;
  side: Side;
  entry: number;
  stop: number;
  target: number;
  reason: string;
  confidence: number;
  contract: string;
  structure: string;
  lots: number;
  qty: number;
  entry_value: number;
  value_at_stop: number;
  value_at_target: number;
  option: { legs: OptionLeg[]; max_loss_per_unit: number; iv: number } | null;
  status: "OPEN" | "TARGET" | "STOP" | "TIME" | "MANUAL" | "TRAIL" | "UNTRACKED";
  exit_at: string | null;
  exit_spot: number | null;
  exit_value: number | null;
  pnl: number | null;
}

export interface Candle {
  symbol?: string;
  ts: string;
  open: number;
  high: number;
  low: number;
  close: number;
}

export interface Trade {
  symbol: string;
  side: Side;
  signal_ts: string;
  entry_ts: string;
  exit_ts: string;
  entry_spot: number;
  exit_spot: number;
  stop: number;
  target: number;
  exit_reason: string;
  structure: string;
  contract: string;
  lots: number;
  qty: number;
  gross_pnl: number;
  costs: number;
  net_pnl: number;
  r_multiple: number | null;
  reason: string;
}

export interface Metrics {
  trades: number;
  net_pnl: number;
  gross_pnl?: number;
  costs?: number;
  return_pct: number;
  cagr_pct?: number | null;
  win_rate?: number;
  avg_win?: number;
  avg_loss?: number;
  profit_factor?: number | null;
  expectancy?: number;
  avg_r?: number | null;
  sharpe?: number | null;
  sortino?: number | null;
  max_drawdown?: number;
  max_drawdown_pct?: number;
  avg_hold_minutes?: number;
  max_consecutive_losses?: number;
  cost_drag_pct?: number;
  exit_reasons?: Record<string, number>;
  by_side?: Record<string, { count: number; sum: number }>;
  by_symbol?: Record<string, { count: number; sum: number }>;
  note?: string;
}

export interface EquityPoint {
  date: string;
  equity: number;
}

export interface BacktestRequest {
  symbols: string[];
  strategy: string;
  params: Record<string, number>;
  instrument: "options" | "futures";
  option_mode: "buy" | "sell" | null;
  start: string | null;
  end: string | null;
}

export interface DataInfo {
  source: string;
  start: string;
  end: string;
  days: number;
  interval?: number;
}

export interface BacktestResult {
  data?: DataInfo;
  id: string;
  kind: "backtest";
  created_at: string;
  request: BacktestRequest;
  metrics: Metrics;
  skipped: Record<string, number>;
  equity: EquityPoint[];
  trades: Trade[];
}

export interface WalkWindow {
  train: [string, string];
  test: [string, string];
  params: Record<string, number>;
  train_score: number | null;
  train_metrics: Partial<Metrics>;
  test_metrics: Partial<Metrics>;
}

export interface WalkForwardResult {
  data?: DataInfo;
  id: string;
  kind: "walkforward";
  created_at: string;
  request: { strategy: string; symbols: string[]; train_days: number; test_days: number; objective: string };
  windows: WalkWindow[];
  oos_metrics: Metrics;
  oos_equity: EquityPoint[];
  grid_size: number;
}

export interface ResultSummary {
  id: string;
  kind: "backtest" | "walkforward";
  created_at: string;
  strategy: string;
  symbols: string[];
  instrument: string | null;
  option_mode: string | null;
  net_pnl: number | null;
  sharpe: number | null;
  trades: number | null;
  data_source: string;
}

export interface JournalStats {
  closed: number;
  net_pnl: number;
  win_rate: number;
  expectancy: number;
  by_strategy: { strategy: string; n: number; pnl: number; win_rate: number }[];
}

export type LiveEvent =
  | { type: "status"; data: LiveStatus }
  | { type: "tick"; data: Price }
  | { type: "candle"; data: Candle & { symbol: string } }
  | { type: "signal"; data: SignalRow }
  | { type: "signal_closed"; data: SignalRow }
  | { type: "skipped"; data: { symbol: string; side: Side; strategy: string; why: string } }
  | { type: "paper"; data: PaperSnapshot }
  | { type: "error"; data: { message: string } };

export interface PaperAccount {
  capital: number;
  start_of_day: number;
  equity: number;
  cash: number;
  invested: number;
  realised_today: number;
  unrealised: number;
  day_pnl: number;
  day_pnl_pct: number | null;
  total_pnl: number;
  charges_today: number;
  trades_today: number;
  closed_today: number;
  wins_today: number;
  open_positions: number;
}

export interface PaperLeg {
  tradingsymbol: string | null;
  label: string;
  action: "BUY" | "SELL";
  right: "CE" | "PE";
  strike: number;
  expiry: string;
  avg: number;
  ltp: number;
}

export interface ProfitLevel {
  r: number;
  index: number;
  option: number;
  pnl: number;
  reached: boolean;
  chance: number | null;
}

export interface LevelTable {
  ready: boolean;
  first?: string;
  last?: string;
  symbols?: Record<string, { n: number; levels: { r: number; chance: number | null }[] }>;
}

export interface PaperPosition {
  id: number;
  levels?: ProfitLevel[];
  initial_stop?: number;
  symbol: string;
  side: Side;
  strategy: string;
  reason: string;
  contract: string;
  structure: string;
  legs: PaperLeg[];
  lots: number;
  lot_size: number;
  qty: number;
  avg: number;
  ltp: number;
  pnl: number;
  pnl_pct: number | null;
  invested: number;
  opened_at: string;
  entry_spot: number;
  spot: number;
  stop: number;
  target: number;
  progress: number | null;
  entry_progress: number | null;
  priced_by: "market" | "model";
  marked_at: string | null;
}

export interface PaperOrder {
  id: string;
  signal_id: number;
  ts: string;
  instrument: string;
  action: "BUY" | "SELL";
  qty: number;
  price: number | null;
  kind: "ENTRY" | "TARGET" | "STOP" | "TIME" | "MANUAL" | "TRAIL" | "UNTRACKED";
  priced_by: "market" | "model" | null;
}

export interface EquityTick {
  ts: string;
  equity: number;
}

export interface PaperSnapshot {
  source: string;
  day: string;
  running: boolean;
  account: PaperAccount;
  positions: PaperPosition[];
  orders?: PaperOrder[];
  closed?: SignalRow[];
  curve?: EquityTick[];
  point?: EquityTick | null;
}
