/** 应用外框：顶栏（市场切换、环境、账户、时区、更新时间）+ 侧栏导航 + 主区。 */
import * as React from "react";
import { Link, NavLink, useLocation, useNavigate, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { apiRequest, marketPrefix, type Market } from "@/api/client";
import { useAuth } from "./auth";
import { useMarket } from "./market-context";
import { MARKET_CONFIG } from "@/markets/config";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/components/ui/cn";
import { useMarketEvents } from "@/data/events";
import { formatTime } from "@/markets/config";

interface AccountSummary {
  id: string;
  name: string;
  currency: string;
  environment: string;
  paused: boolean;
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const { market } = useParams<{ market: string }>();
  const navigate = useNavigate();
  const location = useLocation();
  const { user, session } = useAuth();
  const { environment, accountId, setEnvironment, setAccountId, subscriptionGeneration } = useMarket();
  const config = MARKET_CONFIG[market as Market];
  const [theme, setTheme] = React.useState<"light" | "dark">(() => (localStorage.getItem("trading.theme") as "light" | "dark") || "dark");

  React.useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
    localStorage.setItem("trading.theme", theme);
  }, [theme]);

  const accountsQuery = useQuery<AccountSummary[]>({
    queryKey: [user?.id, environment, market, "accounts"],
    queryFn: () => apiRequest<AccountSummary[]>(`${marketPrefix(market as Market)}/accounts`, { environment }),
    enabled: !!market && !!user,
    retry: false,
  });
  const accounts = accountsQuery.data ?? [];

  React.useEffect(() => {
    // 切换市场后，若当前账户不属于该市场则清空
    if (accountId && accounts.length > 0 && !accounts.some((a) => a.id === accountId)) {
      setAccountId(null);
    }
  }, [accounts, accountId, setAccountId]);

  const events = useMarketEvents({
    enabled: !!user && !!market,
    market: (market as Market) ?? "cn",
    environment,
    accountId,
    generation: subscriptionGeneration,
  });

  const switchMarket = (target: Market) => {
    const sub = location.pathname.split("/")[3] || "overview";
    navigate(`/${target}/${sub === "backtests" || sub === "signals" || sub === "positions" || sub === "risk" || sub === "settings" ? "signals" : "overview"}`);
  };

  if (!config) return null;

  return (
    <div className="flex h-full flex-col">
      <header className="flex h-12 items-center gap-3 border-b border-[var(--border)] px-3">
        <Link to={`/${market}/overview`} className="text-sm font-semibold">
          Trading System
        </Link>
        <div className="flex items-center gap-1 rounded-md bg-[var(--muted)] p-0.5" role="tablist" aria-label="市场切换">
          {(Object.keys(MARKET_CONFIG) as Market[]).map((m) => {
            const allowed = user?.markets.includes(m);
            return (
              <button
                key={m}
                role="tab"
                aria-selected={m === market}
                disabled={!allowed}
                title={allowed ? "" : "未授权访问该市场"}
                className={cn(
                  "rounded px-2 py-1 text-xs font-medium disabled:opacity-40",
                  m === market ? "bg-[var(--bg)] shadow-sm" : "text-[var(--muted-fg)]",
                )}
                onClick={() => switchMarket(m)}
              >
                {MARKET_CONFIG[m].label}
              </button>
            );
          })}
        </div>
        <select
          aria-label="环境"
          className="h-7 rounded border border-[var(--border)] bg-transparent px-1 text-xs"
          value={environment}
          onChange={(e) => setEnvironment(e.target.value as typeof environment)}
        >
          <option value="BACKTEST">回测</option>
          <option value="PAPER">模拟</option>
          <option value="LIVE">实盘</option>
        </select>
        {environment === "LIVE" && <Badge tone="destructive">实盘环境</Badge>}
        <select
          aria-label="账户"
          className="h-7 max-w-40 rounded border border-[var(--border)] bg-transparent px-1 text-xs"
          value={accountId ?? ""}
          onChange={(e) => setAccountId(e.target.value || null)}
        >
          <option value="">{environment === "LIVE" ? "无实盘账户" : "无账户"}</option>
          {accounts.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name} ({a.currency})
            </option>
          ))}
        </select>
        <span className="text-xs text-[var(--muted-fg)]">时区 {config.timezone}</span>
        <span className="text-xs text-[var(--muted-fg)]">
          更新 {events.lastEventAt ? formatTime(events.lastEventAt, config.timezone) : "—"}
        </span>
        <div className="ml-auto flex items-center gap-2">
          <Badge tone={events.connected ? "success" : "warning"}>{events.connected ? "实时连接" : "离线"}</Badge>
          <Button variant="ghost" size="sm" onClick={() => setTheme(theme === "dark" ? "light" : "dark")}>
            {theme === "dark" ? "浅色" : "深色"}
          </Button>
          <span className="text-xs text-[var(--muted-fg)]">
            {user?.display_name} · {user?.role}
          </span>
        </div>
      </header>
      <div className="flex min-h-0 flex-1">
        <nav className="flex w-44 flex-col gap-0.5 border-r border-[var(--border)] p-2" aria-label="专区导航">
          {config.nav.map((item) => (
            <NavLink
              key={item.path}
              to={`/${market}/${item.path}`}
              className={({ isActive }) =>
                cn(
                  "rounded-md px-2 py-1.5 text-sm",
                  isActive ? "bg-[var(--muted)] font-medium" : "text-[var(--muted-fg)] hover:bg-[var(--muted)]/60",
                )
              }
            >
              {item.label}
            </NavLink>
          ))}
          <div className="mt-auto text-xs text-[var(--muted-fg)]">
            <p>{config.description}</p>
          </div>
        </nav>
        <main className="min-w-0 flex-1 overflow-auto p-4">{children}</main>
      </div>
    </div>
  );
}
