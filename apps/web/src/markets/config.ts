/** 市场专区配置：导航、字段名、单位与格式化。 */
import type { Market } from "@/api/client";

export interface NavItem {
  path: string;
  label: string;
  icon: string;
}

export interface MarketConfig {
  market: Market;
  label: string;
  currency: string;
  quoteCurrency: string;
  timezone: string;
  slowTimeframe: string;
  fastTimeframe: string;
  priceDecimals: number;
  nav: NavItem[];
  instrumentLabel: string;
  venueLabel: string;
  description: string;
}

export const MARKET_CONFIG: Record<Market, MarketConfig> = {
  cn: {
    market: "cn",
    label: "A 股",
    currency: "CNY",
    quoteCurrency: "人民币",
    timezone: "Asia/Shanghai",
    slowTimeframe: "1d",
    fastTimeframe: "60m",
    priceDecimals: 2,
    instrumentLabel: "股票",
    venueLabel: "交易所",
    description: "沪深普通 A 股现金账户，只开多仓，遵守 T+1 与涨跌停规则",
    nav: [
      { path: "overview", label: "总览", icon: "LayoutDashboard" },
      { path: "signals", label: "行情与信号", icon: "CandlestickChart" },
      { path: "backtests", label: "回测实验室", icon: "FlaskConical" },
      { path: "positions", label: "持仓与委托", icon: "Wallet" },
      { path: "risk", label: "风控与告警", icon: "ShieldAlert" },
      { path: "settings", label: "配置与审计", icon: "Settings" },
    ],
  },
  crypto: {
    market: "crypto",
    label: "虚拟币",
    currency: "USDT",
    quoteCurrency: "USDT",
    timezone: "UTC",
    slowTimeframe: "4h",
    fastTimeframe: "1h",
    priceDecimals: 2,
    instrumentLabel: "交易对",
    venueLabel: "场所",
    description: "无杠杆虚拟币现货，只开多仓，连续 7×24 交易",
    nav: [
      { path: "overview", label: "总览", icon: "LayoutDashboard" },
      { path: "signals", label: "行情与信号", icon: "CandlestickChart" },
      { path: "backtests", label: "回测实验室", icon: "FlaskConical" },
      { path: "positions", label: "持仓与委托", icon: "Wallet" },
      { path: "risk", label: "风控与告警", icon: "ShieldAlert" },
      { path: "settings", label: "配置与审计", icon: "Settings" },
    ],
  },
};

export function formatNumber(value: string | number | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || value === "") return "—";
  const n = typeof value === "string" ? Number(value) : value;
  if (Number.isNaN(n)) return String(value);
  return n.toLocaleString("zh-CN", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
}

export function formatPercent(value: number | null | undefined, decimals = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "不可计算";
  return `${(value * 100).toFixed(decimals)}%`;
}

export function formatSigned(value: number | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  const s = value.toFixed(decimals);
  return value > 0 ? `+${s}` : s;
}

export function formatTime(iso: string | null | undefined, timezone?: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", { timeZone: timezone, hour12: false });
}
