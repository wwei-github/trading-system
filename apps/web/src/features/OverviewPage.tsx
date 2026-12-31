/** 市场首页与账户概览：聚合授权范围内账户、持仓、风险、行情、对账、任务（F29）。 */
import * as React from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { apiRequest, marketPrefix } from "@/api/client";
import { useMarket } from "@/app/market-context";
import { useScopedQueryKey } from "@/data/queries";
import { useMarketEvents } from "@/data/events";
import { MARKET_CONFIG, formatNumber, formatTime } from "@/markets/config";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, Empty, Skeleton } from "@/components/ui/primitives";
import { FeedPanel, FEED_STATUS_LABEL, feedStatusTone } from "@/features/PaperPanels";
import { LiveEnvironmentBanner } from "@/features/LivePanels";

interface OverviewSection {
  available: boolean;
  reason?: string;
  count?: number;
  items?: any[];
  status?: string;
  risk_used?: string;
  active_alerts?: number;
  pending_exit?: number;
  queued?: number;
  running?: number;
}

interface OverviewResponse {
  market: string;
  mode: "RESEARCH" | "PAPER";
  as_of: string;
  status: string;
  freshness: Record<string, any>;
  account: {
    id: string;
    name: string;
    currency: string;
    paused: boolean;
    pause_reason: string | null;
    cash: string;
    initial_cash: string;
    limits: Record<string, string>;
    limits_version: number;
  } | null;
  sections: Record<string, OverviewSection>;
}

/** 分项可用状态：接口失败、无账户、金额为零、无持仓分别显示不同文案。 */
export function sectionState(section: OverviewSection | undefined, zeroText: string): { kind: "ok" | "empty" | "unavailable" | "error"; text: string } {
  if (!section) return { kind: "error", text: "接口失败" };
  if (section.available === false) return { kind: "unavailable", text: section.reason === "NO_ACCOUNT" ? "无账户" : "不可用" };
  if ((section.count ?? 0) === 0) return { kind: "empty", text: zeroText };
  return { kind: "ok", text: String(section.count) };
}

export function OverviewPage() {
  const { market, environment, accountId } = useMarket();
  const config = MARKET_CONFIG[market];
  const [searchParams] = useSearchParams();
  const overviewKey = useScopedQueryKey("overview");
  const query = useQuery<OverviewResponse>({
    queryKey: overviewKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/overview`, { environment, accountId }),
    retry: false,
  });
  useMarketEvents({
    enabled: true,
    market,
    environment,
    accountId,
    generation: 0,
    onEvent: (ev) => {
      if (["feed.changed", "position.changed", "risk.alert", "alert.changed", "deployment.changed", "run.progress"].includes(ev.type)) {
        // 首页聚合数据在事件到达时重新拉取
        query.refetch();
      }
    },
  });

  const data = query.data;
  const riskSection = data?.sections.risk;
  const positionsSection = data?.sections.positions;
  const decisions = data?.sections.decisions?.items ?? [];
  const jobs = data?.sections.jobs;
  const focus = searchParams.get("focus");

  if (query.isLoading) {
    return (
      <div className="flex flex-col gap-4">
        <h1 className="text-lg font-semibold">{config.label} · 总览</h1>
        <div className="grid gap-3 md:grid-cols-4">
          {[0, 1, 2, 3].map((i) => (
            <Skeleton key={i} className="h-24 w-full" />
          ))}
        </div>
      </div>
    );
  }

  if (query.isError) {
    return (
      <div className="flex flex-col gap-4">
        <h1 className="text-lg font-semibold">{config.label} · 总览</h1>
        <Alert tone="destructive" title="概览加载失败">
          接口失败，请稍后重试；下方分项状态不可用。
        </Alert>
        <Button className="w-fit" variant="outline" onClick={() => query.refetch()}>
          重试
        </Button>
      </div>
    );
  }

  if (!data) return null;

  const positionsState = sectionState(positionsSection, "无持仓");
  const riskState = sectionState(riskSection, "零占用");

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-lg font-semibold">{config.label} · 总览</h1>
        <Badge tone={data.mode === "PAPER" ? "default" : "outline"}>{data.mode === "PAPER" ? "模拟运行" : "研究模式"}</Badge>
        <Badge tone={environment === "PAPER" ? "default" : "muted"}>当前环境 {environment}</Badge>
        <span className="text-xs text-[var(--muted-fg)]">
          时钟 {formatTime(data.as_of, config.timezone)} · {config.timezone}
        </span>
        {data.account && (
          <span className="text-xs text-[var(--muted-fg)]">
            账户 {data.account.name}（{data.account.currency}）
          </span>
        )}
      </div>

      <LiveEnvironmentBanner />

      {data.mode === "RESEARCH" ? (
        <>
          <div className="grid gap-3 md:grid-cols-3">
            <Card>
              <CardHeader>
                <CardTitle>数据集</CardTitle>
                <CardDescription>已发布行情快照</CardDescription>
              </CardHeader>
              <CardContent className="flex items-end justify-between">
                <span className="num text-2xl font-semibold" data-testid="datasets-count">
                  {data.sections.datasets?.count ?? 0}
                </span>
                <Link to={`/${market}/backtests`} className="text-xs underline">
                  前往回测实验室
                </Link>
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>实验任务</CardTitle>
                <CardDescription>最近回测</CardDescription>
              </CardHeader>
              <CardContent className="flex flex-col gap-1 text-xs">
                {(data.sections.runs?.items ?? []).length === 0 ? (
                  <span className="text-[var(--muted-fg)]">暂无实验</span>
                ) : (
                  (data.sections.runs?.items ?? []).map((r: any) => (
                    <Link key={r.id} to={`/${market}/backtests/${r.id}`} className="underline">
                      {r.id} · {r.status}
                    </Link>
                  ))
                )}
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>模拟账户</CardTitle>
                <CardDescription>当前市场尚未建立模拟账户</CardDescription>
              </CardHeader>
              <CardContent>
                <Link to={`/${market}/settings`} className="text-xs underline">
                  前往配置与审计创建模拟账户
                </Link>
              </CardContent>
            </Card>
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            <Card>
              <CardHeader>
                <CardTitle>持仓</CardTitle>
              </CardHeader>
              <CardContent>
                <Badge tone="muted">无账户</Badge>
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>风险</CardTitle>
              </CardHeader>
              <CardContent>
                <Badge tone="muted">无账户</Badge>
              </CardContent>
            </Card>
          </div>
        </>
      ) : (
        <>
          <div className="grid gap-3 md:grid-cols-4">
            <Card>
              <CardHeader>
                <CardTitle>账户资金</CardTitle>
                <CardDescription>
                  {data.account?.paused ? `已暂停新仓：${data.account.pause_reason ?? "—"}` : "运行中"}
                </CardDescription>
              </CardHeader>
              <CardContent>
                <p className="num text-xl font-semibold">
                  {formatNumber(data.account?.cash, 2)} {data.account?.currency}
                </p>
                <p className="text-xs text-[var(--muted-fg)]">初始 {formatNumber(data.account?.initial_cash, 2)}</p>
              </CardContent>
            </Card>
            <Link to={`/${market}/positions`} className="block">
              <Card className={focus === "positions" ? "ring-2 ring-[var(--border)]" : ""}>
                <CardHeader>
                  <CardTitle>持仓</CardTitle>
                  <CardDescription>{positionsState.kind === "empty" ? "无持仓" : "当前开放持仓"}</CardDescription>
                </CardHeader>
                <CardContent className="flex items-end justify-between">
                  <span className="num text-xl font-semibold">{positionsSection?.count ?? 0}</span>
                  <span className="text-xs underline">查看明细</span>
                </CardContent>
              </Card>
            </Link>
            <Link to={`/${market}/risk`} className="block">
              <Card className={focus === "risk" ? "ring-2 ring-[var(--border)]" : ""}>
                <CardHeader>
                  <CardTitle>风险占用</CardTitle>
                  <CardDescription>活跃告警 {riskSection?.active_alerts ?? 0}</CardDescription>
                </CardHeader>
                <CardContent className="flex items-end justify-between">
                  <span className="num text-xl font-semibold">{formatNumber(riskSection?.risk_used, 2)}</span>
                  <span className="text-xs underline">查看风控</span>
                </CardContent>
              </Card>
            </Link>
            <Link to={`/${market}/positions?tab=orders`} className="block">
              <Card>
                <CardHeader>
                  <CardTitle>待退出 / 任务</CardTitle>
                  <CardDescription>受阻或待处理退出</CardDescription>
                </CardHeader>
                <CardContent className="flex items-end justify-between">
                  <span className="num text-xl font-semibold">{riskSection?.pending_exit ?? 0}</span>
                  <span className="text-xs text-[var(--muted-fg)]">
                    任务 排队 {jobs?.queued ?? 0} · 运行 {jobs?.running ?? 0}
                  </span>
                </CardContent>
              </Card>
            </Link>
          </div>

          <div className="grid gap-3 md:grid-cols-3">
            <Card>
              <CardHeader>
                <CardTitle>行情与对账</CardTitle>
                <CardDescription>数据新鲜度</CardDescription>
              </CardHeader>
              <CardContent className="flex flex-col gap-2 text-xs">
                <div className="flex items-center gap-2">
                  <span>行情</span>
                  <Badge tone={feedStatusTone(data.freshness.feed_status ?? "CONNECTED", false)}>
                    {FEED_STATUS_LABEL[data.freshness.feed_status] ?? data.freshness.feed_status ?? "—"}
                  </Badge>
                  <span className="text-[var(--muted-fg)]">定稿 {formatTime(data.freshness.feed_last_final_at, config.timezone)}</span>
                </div>
                <div className="flex items-center gap-2">
                  <span>对账</span>
                  <Badge tone={data.sections.reconciliation?.status === "MATCHED" ? "success" : data.sections.reconciliation?.status === "DIFF" ? "destructive" : "muted"}>
                    {data.sections.reconciliation?.status === "NEVER" ? "尚未对账" : data.sections.reconciliation?.status ?? "—"}
                  </Badge>
                  <span className="text-[var(--muted-fg)]">最近 {formatTime(data.freshness.last_reconciliation_at, config.timezone)}</span>
                </div>
              </CardContent>
            </Card>
            <Card className="md:col-span-2">
              <CardHeader>
                <CardTitle>最近信号</CardTitle>
                <CardDescription>研究回测产生的最近决策</CardDescription>
              </CardHeader>
              <CardContent className="flex flex-col gap-1 text-xs">
                {decisions.length === 0 ? (
                  <span className="text-[var(--muted-fg)]">暂无信号</span>
                ) : (
                  decisions.map((d: any) => (
                    <Link key={d.id} to={`/${market}/signals/${d.id}`} className="flex items-center gap-2 hover:underline">
                      <Badge tone={d.selected_strategy ? "success" : "muted"}>{d.selected_strategy ?? "未开仓"}</Badge>
                      <span>{d.reason_code}</span>
                      <span className="text-[var(--muted-fg)]">{d.stage}</span>
                    </Link>
                  ))
                )}
              </CardContent>
            </Card>
          </div>
        </>
      )}

      <FeedPanel compact />
    </div>
  );
}
