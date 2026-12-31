/** 行情与信号：标的搜索、K 线与指标、决策列表与详情抽屉（F05/F08/F13）。 */
import * as React from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { apiRequest, marketPrefix } from "@/api/client";
import { useMarket } from "@/app/market-context";
import { useScopedQueryKey } from "@/data/queries";
import { MARKET_CONFIG } from "@/markets/config";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, Empty, Input, Select, Sheet, Skeleton } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { PriceChart } from "@/components/charts/PriceChart";
import { RecentViewsPanel, WatchlistPanel, ColumnSettingsPanel } from "@/features/WatchlistPanel";

interface Instrument {
  id: string;
  venue: string;
  symbol: string;
  name: string;
  status: string;
  price_tick: string;
  quantity_step: string;
}

interface Dataset {
  id: string;
  name: string;
  timeframe: string;
  timeframes: string[];
  start_at: string | null;
  end_at: string | null;
  row_count: number;
  instruments: string[];
}

interface Decision {
  id: string;
  run_id: string | null;
  instrument_id: string;
  close_at: string;
  raw_signals: { strategy: string; direction: string; confirmed: boolean }[];
  regime: string;
  selected_strategy: string | null;
  stage: string;
  reason_code: string;
  plan_id: string | null;
}

const REASON_LABEL: Record<string, string> = {
  NO_SIGNAL: "无信号",
  OPPOSITE: "两套策略方向相反，本轮未开仓",
  A_PRIORITY: "同向竞争，A 优先",
  A_BREAKOUT: "A 突破获选",
  B_RESUME: "B 恢复获选",
  B_NOT_ALLOWED: "B 未获环境许可",
  OCCUPIED: "标的有未完成计划或持仓",
  LONG_ONLY: "仅允许做多",
  BATCH_LIMIT: "合计超出批次限额",
  PLAN_CREATED: "已生成计划",
  WARMUP_REQUIRED: "预热不足",
  DATA_GAP: "数据缺口",
  PRICE_OUT_OF_RANGE: "价格越界",
  T_PLUS_ONE: "T+1 不可卖",
  ORDER_UNKNOWN: "订单状态未知",
};

export function SignalsPage() {
  const { market, environment, accountId } = useMarket();
  const config = MARKET_CONFIG[market];
  const navigate = useNavigate();
  const { decisionId } = useParams<{ decisionId?: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const datasetId = searchParams.get("dataset_id") ?? "";
  const instrumentId = searchParams.get("instrument_id") ?? "";
  const [query, setQuery] = React.useState("");
  const [selectedDecision, setSelectedDecision] = React.useState<string | null>(decisionId ?? null);

  const instrumentsKey = useScopedQueryKey("instruments", { query });
  const instrumentsQuery = useQuery<{ items: Instrument[] }>({
    queryKey: instrumentsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/instruments?query=${encodeURIComponent(query)}`, { environment, accountId }),
  });
  const [showPersonal, setShowPersonal] = React.useState(false);
  const datasetsQuery = useQuery<{ items: Dataset[] }>({
    queryKey: useScopedQueryKey("datasets"),
    queryFn: () => apiRequest(`${marketPrefix(market)}/datasets`, { environment, accountId }),
  });
  const datasets = datasetsQuery.data?.items ?? [];
  const activeDataset = datasets.find((d) => d.id === datasetId) ?? datasets[0];
  const instruments = instrumentsQuery.data?.items ?? [];
  const activeInstrument = instruments.find((i) => i.id === instrumentId) ?? instruments[0];

  // 记录最近浏览（F33）
  React.useEffect(() => {
    if (!activeInstrument) return;
    apiRequest(`${marketPrefix(market)}/recent-views`, { method: "POST", body: { instrument_id: activeInstrument.id }, environment, accountId }).catch(() => {});
  }, [activeInstrument?.id, market, environment, accountId]);

  React.useEffect(() => {
    if (activeDataset && !datasetId) {
      const next = new URLSearchParams(searchParams);
      next.set("dataset_id", activeDataset.id);
      setSearchParams(next, { replace: true });
    }
  }, [activeDataset, datasetId, searchParams, setSearchParams]);

  React.useEffect(() => {
    if (activeInstrument && !instrumentId) {
      const next = new URLSearchParams(searchParams);
      next.set("instrument_id", activeInstrument.id);
      setSearchParams(next, { replace: true });
    }
  }, [activeInstrument, instrumentId, searchParams, setSearchParams]);

  const barsQuery = useQuery<{ items: any[] }>({
    queryKey: useScopedQueryKey("bars", { dataset: activeDataset?.id, instrument: activeInstrument?.id }),
    queryFn: () =>
      apiRequest(
        `${marketPrefix(market)}/bars?dataset_id=${activeDataset!.id}&instrument_id=${activeInstrument!.id}&timeframe=${activeDataset!.timeframe}`,
        { environment, accountId },
      ),
    enabled: !!activeDataset && !!activeInstrument,
  });
  const indicatorsQuery = useQuery<{ items: any[] }>({
    queryKey: useScopedQueryKey("indicators", { dataset: activeDataset?.id, instrument: activeInstrument?.id }),
    queryFn: () =>
      apiRequest(
        `${marketPrefix(market)}/indicators?dataset_id=${activeDataset!.id}&instrument_id=${activeInstrument!.id}&timeframe=${activeDataset!.timeframe}`,
        { environment, accountId },
      ),
    enabled: !!activeDataset && !!activeInstrument,
  });
  const decisionsQuery = useQuery<{ items: Decision[] }>({
    queryKey: useScopedQueryKey("decisions", { limit: 50 }),
    queryFn: () => apiRequest(`${marketPrefix(market)}/decisions?limit=50`, { environment, accountId }),
  });
  const decisionDetailQuery = useQuery<any>({
    queryKey: useScopedQueryKey("decision-detail", { id: selectedDecision }),
    queryFn: () => apiRequest(`${marketPrefix(market)}/decisions/${selectedDecision}`, { environment, accountId }),
    enabled: !!selectedDecision,
  });

  const bars = barsQuery.data?.items ?? [];
  const indicators = indicatorsQuery.data?.items ?? [];
  const overlays = React.useMemo(() => {
    const align = (key: string) =>
      bars.map((b) => {
        const ind = indicators.find((i) => i.close_at === b.close_at);
        return ind && ind[key] !== null && ind[key] !== undefined ? Number(ind[key]) : null;
      });
    return [
      { name: "SMA20", color: "#f59e0b", points: align("sma20") },
      { name: "SMA50", color: "#3b82f6", points: align("sma50") },
      { name: "SMA200", color: "#a855f7", points: align("sma200") },
    ];
  }, [bars, indicators]);

  const decisionMarkers = React.useMemo(
    () =>
      (decisionsQuery.data?.items ?? [])
        .filter((d) => d.selected_strategy && d.instrument_id === activeInstrument?.id)
        .map((d) => {
          const idx = bars.findIndex((b) => b.close_at === d.close_at);
          return idx >= 0 ? { index: idx, label: `${d.selected_strategy} · ${REASON_LABEL[d.reason_code] ?? d.reason_code}`, color: "#ef4444" } : null;
        })
        .filter(Boolean) as { index: number; label: string; color: string }[],
    [decisionsQuery.data, bars, activeInstrument],
  );

  if (!datasetsQuery.isLoading && datasets.length === 0) {
    return (
      <div className="flex flex-col gap-4">
        <h1 className="text-lg font-semibold">{config.label} · 行情与信号</h1>
        <Empty title="尚无已发布的数据集" description="请前往回测实验室导入样例行情并发布快照。" />
        <Button className="w-fit" onClick={() => navigate(`/${market}/backtests`)}>
          前往回测实验室
        </Button>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-lg font-semibold">{config.label} · 行情与信号</h1>
        <Select
          aria-label="数据集"
          className="w-64"
          value={activeDataset?.id ?? ""}
          onChange={(e) => {
            const next = new URLSearchParams(searchParams);
            next.set("dataset_id", e.target.value);
            next.delete("instrument_id");
            setSearchParams(next);
          }}
        >
          {datasets.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name} ({d.row_count} 根)
            </option>
          ))}
        </Select>
        <Input
          aria-label="搜索标的"
          className="w-56"
          placeholder={`搜索${config.instrumentLabel} / 代码 / 别名`}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <Select
          aria-label="标的"
          className="w-64"
          value={activeInstrument?.id ?? ""}
          onChange={(e) => {
            const next = new URLSearchParams(searchParams);
            next.set("instrument_id", e.target.value);
            setSearchParams(next);
          }}
        >
          {instruments.map((i) => (
            <option key={i.id} value={i.id}>
              {i.symbol} {i.name} · {i.venue}
            </option>
          ))}
        </Select>
        <Button size="sm" variant="outline" onClick={() => setShowPersonal((v) => !v)}>
          {showPersonal ? "收起自选与列设置" : "自选与列设置"}
        </Button>
      </div>

      {showPersonal && (
        <div className="grid gap-3 lg:grid-cols-2">
          <div className="flex flex-col gap-3">
            <WatchlistPanel
              activeInstrumentId={activeInstrument?.id ?? null}
              onSelect={(id) => {
                const next = new URLSearchParams(searchParams);
                next.set("instrument_id", id);
                setSearchParams(next);
              }}
            />
            <RecentViewsPanel
              onSelect={(id) => {
                const next = new URLSearchParams(searchParams);
                next.set("instrument_id", id);
                setSearchParams(next);
              }}
            />
          </div>
          <ColumnSettingsPanel />
        </div>
      )}

      {activeDataset && activeInstrument && (
        <Card>
          <CardHeader>
            <CardTitle>
              {activeInstrument.symbol} {activeInstrument.name} · {activeDataset.timeframe} · {activeDataset.row_count} 根
            </CardTitle>
          </CardHeader>
          <CardContent>
            {barsQuery.isLoading ? (
              <Skeleton className="h-80 w-full" />
            ) : barsQuery.isError ? (
              <Alert tone="destructive">行情加载失败</Alert>
            ) : (
              <PriceChart bars={bars} overlays={overlays} markers={decisionMarkers} height={380} timezone={config.timezone} />
            )}
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>决策记录</CardTitle>
        </CardHeader>
        <CardContent>
          {decisionsQuery.isLoading ? (
            <Skeleton className="h-24 w-full" />
          ) : (decisionsQuery.data?.items.length ?? 0) === 0 ? (
            <Empty title="暂无决策" description="运行一次回测后，这里会列出每根 K 线的裁决结果。" />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>收盘时间</TableHead>
                  <TableHead>原始信号</TableHead>
                  <TableHead>环境</TableHead>
                  <TableHead>获选</TableHead>
                  <TableHead>阶段</TableHead>
                  <TableHead>原因</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {decisionsQuery.data!.items.slice(0, 30).map((d) => (
                  <TableRow key={d.id} className="cursor-pointer" onClick={() => { setSelectedDecision(d.id); navigate(`/${market}/signals/${d.id}`, { replace: true }); }}>
                    <TableCell className="num text-xs">{d.close_at.slice(0, 16).replace("T", " ")}</TableCell>
                    <TableCell className="text-xs">
                      {d.raw_signals.length === 0 ? "—" : d.raw_signals.map((s) => `${s.strategy} ${s.direction === "LONG" ? "多" : "空"}`).join(" / ")}
                    </TableCell>
                    <TableCell className="text-xs">{d.regime}</TableCell>
                    <TableCell>{d.selected_strategy ? <Badge tone="success">{d.selected_strategy}</Badge> : "—"}</TableCell>
                    <TableCell className="text-xs">{d.stage}</TableCell>
                    <TableCell className="text-xs">{REASON_LABEL[d.reason_code] ?? d.reason_code}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Sheet open={!!selectedDecision} onOpenChange={(v) => { if (!v) { setSelectedDecision(null); navigate(`/${market}/signals`, { replace: true }); } }} title="决策详情">
        {decisionDetailQuery.isLoading ? (
          <Skeleton className="h-32 w-full" />
        ) : decisionDetailQuery.data ? (
          <div className="flex flex-col gap-3 text-sm">
            <div className="flex flex-wrap gap-2">
              <Badge tone={decisionDetailQuery.data.selected_strategy ? "success" : "muted"}>
                {decisionDetailQuery.data.selected_strategy ?? "未开仓"}
              </Badge>
              <Badge tone="outline">{REASON_LABEL[decisionDetailQuery.data.reason_code] ?? decisionDetailQuery.data.reason_code}</Badge>
              <Badge tone="muted">{decisionDetailQuery.data.stage}</Badge>
            </div>
            <p className="text-xs text-[var(--muted-fg)]">
              收盘时间 {decisionDetailQuery.data.close_at} · 环境 {decisionDetailQuery.data.regime}
            </p>
            <div>
              <p className="text-xs font-medium text-[var(--muted-fg)]">原始信号</p>
              {decisionDetailQuery.data.raw_signals.length === 0 ? (
                <p className="text-xs">无原始确认</p>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>策略</TableHead>
                      <TableHead>方向</TableHead>
                      <TableHead>确认</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {decisionDetailQuery.data.raw_signals.map((s: any, i: number) => (
                      <TableRow key={i}>
                        <TableCell>{s.strategy}</TableCell>
                        <TableCell>{s.direction}</TableCell>
                        <TableCell>{s.confirmed ? "是" : "否"}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </div>
            {decisionDetailQuery.data.evidence?.signal && (
              <div>
                <p className="text-xs font-medium text-[var(--muted-fg)]">条件实值与冻结参数</p>
                <pre className="overflow-auto rounded bg-[var(--muted)] p-2 text-xs">{JSON.stringify(decisionDetailQuery.data.evidence.signal, null, 2)}</pre>
              </div>
            )}
            {decisionDetailQuery.data.plan ? (
              <div>
                <p className="text-xs font-medium text-[var(--muted-fg)]">计划</p>
                <pre className="overflow-auto rounded bg-[var(--muted)] p-2 text-xs">{JSON.stringify(decisionDetailQuery.data.plan, null, 2)}</pre>
              </div>
            ) : (
              <p className="text-xs text-[var(--muted-fg)]">订单区：无委托</p>
            )}
          </div>
        ) : (
          <Alert tone="destructive">决策加载失败</Alert>
        )}
      </Sheet>
    </div>
  );
}
