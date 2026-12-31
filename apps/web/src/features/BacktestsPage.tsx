/** 回测实验室：数据导入与发布、参数预检、提交回测、任务进度/取消/重跑、报告与逐笔复盘（F06/F07/F11/F12/F21）。 */
import * as React from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest, marketPrefix, newIdempotencyKey } from "@/api/client";
import { useMarket } from "@/app/market-context";
import { useScopedQueryKey } from "@/data/queries";
import { useMarketEvents } from "@/data/events";
import { MARKET_CONFIG, formatNumber, formatPercent, formatTime } from "@/markets/config";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, Empty, Field, Input, Select, Skeleton, Tabs } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { EquityChart } from "@/components/charts/PriceChart";

interface Dataset {
  id: string;
  name: string;
  timeframe: string;
  timeframes: string[];
  row_count: number;
  start_at: string | null;
  end_at: string | null;
  instruments: string[];
  source: string;
}

interface RunSummary {
  run_id: string;
  status: string;
  progress: number;
  strategies: string[];
  fill_model: string;
  dataset_id: string;
  created_at: string | null;
  error: string | null;
  result?: any;
}

interface Instrument {
  id: string;
  symbol: string;
  name: string;
}

const STATUS_TONE: Record<string, "success" | "warning" | "destructive" | "muted" | "default"> = {
  QUEUED: "muted",
  RUNNING: "default",
  SUCCEEDED: "success",
  CANCEL_REQUESTED: "warning",
  CANCELLED: "warning",
  FAILED: "destructive",
};

const STATUS_LABEL: Record<string, string> = {
  QUEUED: "排队中",
  RUNNING: "运行中",
  SUCCEEDED: "已完成",
  CANCEL_REQUESTED: "取消中",
  CANCELLED: "已取消",
  FAILED: "失败",
};

export function BacktestsPage() {
  const { market, environment, accountId } = useMarket();
  const config = MARKET_CONFIG[market];
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { runId } = useParams<{ runId?: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = searchParams.get("tab") ?? "new";

  const datasetsKey = useScopedQueryKey("datasets");
  const datasetsQuery = useQuery<{ items: Dataset[] }>({
    queryKey: datasetsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/datasets`, { environment, accountId }),
  });
  const runsKey = useScopedQueryKey("backtests");
  const runsQuery = useQuery<{ items: RunSummary[] }>({
    queryKey: runsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/backtests?limit=50`, { environment, accountId }),
  });
  const instrumentsQuery = useQuery<{ items: Instrument[] }>({
    queryKey: useScopedQueryKey("instruments"),
    queryFn: () => apiRequest(`${marketPrefix(market)}/instruments`, { environment, accountId }),
  });
  const catalogQuery = useQuery<any>({
    queryKey: useScopedQueryKey("model-catalog"),
    queryFn: () => apiRequest(`${marketPrefix(market)}/model-catalog`, { environment, accountId }),
  });
  const runs = runsQuery.data?.items ?? [];
  const datasets = datasetsQuery.data?.items ?? [];

  // 本地状态：表单
  const [datasetChoice, setDatasetChoice] = React.useState("");
  const [instrumentChoice, setInstrumentChoice] = React.useState("");
  const [strategies, setStrategies] = React.useState<string[]>(["A"]);
  const [initialCash, setInitialCash] = React.useState(market === "cn" ? "100000.00" : "10000.00");
  const [fillModel, setFillModel] = React.useState("NEXT_OPEN");
  const [bBranch, setBBranch] = React.useState("B0");
  const [bMode, setBMode] = React.useState("fixed");
  const [formError, setFormError] = React.useState<string | null>(null);
  const [validation, setValidation] = React.useState<any>(null);
  const [submitting, setSubmitting] = React.useState(false);
  const idemKeyRef = React.useRef(newIdempotencyKey());

  const activeDataset = datasets.find((d) => d.id === datasetChoice) ?? datasets[0];
  const instruments = (instrumentsQuery.data?.items ?? []).filter((i) => !activeDataset || activeDataset.instruments.includes(i.id) || activeDataset.instruments.length === 0);
  const activeInstrument = instruments.find((i) => i.id === instrumentChoice) ?? instruments[0];

  // 进度订阅
  useMarketEvents({
    enabled: true,
    market,
    environment,
    accountId,
    generation: 0,
    onEvent: (ev) => {
      if (ev.type === "run.progress") {
        qc.invalidateQueries({ queryKey: runsKey });
        if (runId) qc.invalidateQueries({ queryKey: useScopedQueryKey("backtest-detail", { id: runId }) });
      }
    },
  });

  const buildPayload = () => ({
    dataset_id: activeDataset?.id,
    instrument_id: activeInstrument?.id,
    strategies: strategies.includes("AB") ? ["A", "B"] : strategies,
    timeframes: { slow: activeDataset?.timeframe ?? config.slowTimeframe, fast: config.fastTimeframe },
    initial_cash: { currency: config.currency, amount: initialCash },
    fill_model: fillModel,
    seed: 42,
    b_branch: bBranch,
    b_mode: bMode,
  });

  const validate = async () => {
    setFormError(null);
    setValidation(null);
    try {
      const res = await apiRequest(`${marketPrefix(market)}/backtests/validate`, { method: "POST", body: buildPayload(), environment, accountId });
      setValidation(res);
    } catch (err: any) {
      setFormError(err.message || "预检失败");
      if (err.details) setValidation({ valid: false, error: err.code, details: err.details });
    }
  };

  const submit = async () => {
    setFormError(null);
    setSubmitting(true);
    try {
      const run = await apiRequest<RunSummary>(`${marketPrefix(market)}/backtests`, {
        method: "POST",
        body: buildPayload(),
        environment,
        accountId,
        idempotencyKey: idemKeyRef.current,
      });
      idemKeyRef.current = newIdempotencyKey();
      qc.invalidateQueries({ queryKey: runsKey });
      navigate(`/${market}/backtests/${run.run_id}`);
    } catch (err: any) {
      setFormError(err.message || "提交失败");
    } finally {
      setSubmitting(false);
    }
  };

  const detailKey = useScopedQueryKey("backtest-detail", { id: runId });
  const detailQuery = useQuery<any>({
    queryKey: detailKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/backtests/${runId}`, { environment, accountId }),
    enabled: !!runId,
    refetchInterval: (q) => {
      const data = q.state.data as RunSummary | undefined;
      return data && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(data.status) ? 1500 : false;
    },
  });
  const timelineQuery = useQuery<any>({
    queryKey: useScopedQueryKey("timeline", { id: runId }),
    queryFn: () => apiRequest(`${marketPrefix(market)}/backtests/${runId}/timeline`, { environment, accountId }),
    enabled: !!runId && detailQuery.data?.status === "SUCCEEDED",
  });
  const reportQuery = useQuery<any>({
    queryKey: useScopedQueryKey("report", { id: runId }),
    queryFn: () => apiRequest(`${marketPrefix(market)}/backtests/${runId}/report`, { environment, accountId }),
    enabled: !!runId && detailQuery.data?.status === "SUCCEEDED",
  });

  const cancelMutation = useMutation({
    mutationFn: (id: string) => apiRequest(`${marketPrefix(market)}/backtests/${id}/cancel`, { method: "POST", environment, accountId }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: runsKey });
      qc.invalidateQueries({ queryKey: detailKey });
    },
  });
  const rerunMutation = useMutation({
    mutationFn: (id: string) => apiRequest<RunSummary>(`${marketPrefix(market)}/backtests/${id}/rerun`, { method: "POST", environment, accountId }),
    onSuccess: (run) => {
      qc.invalidateQueries({ queryKey: runsKey });
      navigate(`/${market}/backtests/${run.run_id}`);
    },
  });

  const detail = detailQuery.data;
  const report = reportQuery.data ?? detail?.result;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-lg font-semibold">{config.label} · 回测实验室</h1>
        <Tabs
          value={tab}
          onValueChange={(v) => {
            const next = new URLSearchParams(searchParams);
            next.set("tab", v);
            setSearchParams(next);
          }}
          items={[
            { value: "new", label: "新建回测" },
            { value: "data", label: "数据管理" },
            { value: "runs", label: "任务列表" },
          ]}
        />
      </div>

      {tab === "data" && <DataPanel market={market} datasets={datasets} onChanged={() => qc.invalidateQueries({ queryKey: datasetsKey })} />}

      {tab === "runs" && (
        <Card>
          <CardHeader>
            <CardTitle>回测任务</CardTitle>
            <CardDescription>按状态筛选、取消、重跑。刷新页面后任务状态从服务端恢复。</CardDescription>
          </CardHeader>
          <CardContent>
            {runsQuery.isLoading ? (
              <Skeleton className="h-24 w-full" />
            ) : runs.length === 0 ? (
              <Empty title="暂无回测任务" description="在「新建回测」中提交第一次实验。" />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>运行</TableHead>
                    <TableHead>策略</TableHead>
                    <TableHead>状态</TableHead>
                    <TableHead>进度</TableHead>
                    <TableHead>创建时间</TableHead>
                    <TableHead>操作</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {runs.map((r) => (
                    <TableRow key={r.run_id}>
                      <TableCell>
                        <button className="num text-xs underline" onClick={() => navigate(`/${market}/backtests/${r.run_id}`)}>
                          {r.run_id}
                        </button>
                      </TableCell>
                      <TableCell className="text-xs">{r.strategies.join("+")}</TableCell>
                      <TableCell>
                        <Badge tone={STATUS_TONE[r.status] ?? "muted"}>{STATUS_LABEL[r.status] ?? r.status}</Badge>
                      </TableCell>
                      <TableCell className="num text-xs">{Math.round((r.progress ?? 0) * 100)}%</TableCell>
                      <TableCell className="text-xs">{formatTime(r.created_at, config.timezone)}</TableCell>
                      <TableCell className="flex gap-1">
                        {["QUEUED", "RUNNING"].includes(r.status) && (
                          <Button size="sm" variant="outline" onClick={() => cancelMutation.mutate(r.run_id)}>
                            取消
                          </Button>
                        )}
                        {["SUCCEEDED", "CANCELLED", "FAILED"].includes(r.status) && (
                          <Button size="sm" variant="outline" onClick={() => rerunMutation.mutate(r.run_id)}>
                            重跑
                          </Button>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>
        </Card>
      )}

      {tab === "new" && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader>
              <CardTitle>新建回测</CardTitle>
              <CardDescription>仅允许本市场快照；预热从同一快照向前取。</CardDescription>
            </CardHeader>
            <CardContent className="flex flex-col gap-3">
              {datasets.length === 0 ? (
                <Alert tone="warning">还没有已发布的数据集。请先在「数据管理」导入并发布样例快照。</Alert>
              ) : (
                <>
                  <Field label="数据快照">
                    <Select value={activeDataset?.id ?? ""} onChange={(e) => setDatasetChoice(e.target.value)}>
                      {datasets.map((d) => (
                        <option key={d.id} value={d.id}>
                          {d.name} · {d.row_count} 根
                        </option>
                      ))}
                    </Select>
                  </Field>
                  <Field label={config.instrumentLabel}>
                    <Select value={activeInstrument?.id ?? ""} onChange={(e) => setInstrumentChoice(e.target.value)}>
                      {instruments.map((i) => (
                        <option key={i.id} value={i.id}>
                          {i.symbol} {i.name}
                        </option>
                      ))}
                    </Select>
                  </Field>
                  <Field label="策略">
                    <div className="flex gap-3 text-sm">
                      {["A", "B", "AB"].map((s) => (
                        <label key={s} className="flex items-center gap-1">
                          <input
                            type="checkbox"
                            checked={strategies.includes(s)}
                            onChange={(e) => {
                              const next = e.target.checked ? [...strategies, s] : strategies.filter((x) => x !== s);
                              setStrategies(next.length ? next : ["A"]);
                            }}
                          />
                          {s === "A" ? "A 压缩突破" : s === "B" ? "B 趋势回调" : "A+B 组合"}
                        </label>
                      ))}
                    </div>
                  </Field>
                  {strategies.includes("B") && (
                    <div className="grid grid-cols-2 gap-2">
                      <Field label="B 分支">
                        <Select value={bBranch} onChange={(e) => setBBranch(e.target.value)}>
                          {["B0", "B1", "B2", "B3"].map((b) => (
                            <option key={b} value={b}>
                              {b}
                            </option>
                          ))}
                        </Select>
                      </Field>
                      <Field label="B 退出方式">
                        <Select value={bMode} onChange={(e) => setBMode(e.target.value)}>
                          <option value="fixed">fixed 前高止盈</option>
                          <option value="trail">trail 跟踪止损</option>
                        </Select>
                      </Field>
                    </div>
                  )}
                  <div className="grid grid-cols-2 gap-2">
                    <Field label={`初始资金（${config.currency}）`}>
                      <Input value={initialCash} onChange={(e) => setInitialCash(e.target.value)} inputMode="decimal" />
                    </Field>
                    <Field label="撮合模型">
                      <Select value={fillModel} onChange={(e) => setFillModel(e.target.value)}>
                        {(catalogQuery.data?.fill_models ?? []).map((m: any) => (
                          <option key={m.id} value={m.id}>
                            {m.label}
                          </option>
                        ))}
                      </Select>
                    </Field>
                  </div>
                  {formError && <Alert tone="destructive">{formError}</Alert>}
                  {validation?.valid && (
                    <Alert tone="success" title="预检通过">
                      有效样本 {validation.normalized.bar_count} 根，预热需要 {validation.normalized.warmup_required} 根。
                      {validation.warnings?.length ? ` ${validation.warnings.join("；")}` : ""}
                    </Alert>
                  )}
                  {validation && validation.valid === false && (
                    <Alert tone="destructive" title={validation.error ?? "预检未通过"}>
                      {validation.details ? JSON.stringify(validation.details) : "请修正参数"}
                    </Alert>
                  )}
                  <div className="flex gap-2">
                    <Button variant="outline" onClick={validate} disabled={!activeDataset}>
                      参数预检
                    </Button>
                    <Button onClick={submit} disabled={!activeDataset || submitting}>
                      {submitting ? "提交中…" : "提交回测"}
                    </Button>
                  </div>
                  <p className="text-xs text-[var(--muted-fg)]">
                    当前模型：{fillModel === "NEXT_OPEN" ? "次开盘近似（理想成交假设）" : fillModel}。样例数据不含真实盘口。
                  </p>
                </>
              )}
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>实验说明</CardTitle>
            </CardHeader>
            <CardContent className="flex flex-col gap-2 text-sm text-[var(--muted-fg)]">
              <p>A：带宽位于最近 120 个带宽最低 20% 时，收盘严格突破此前 55 根最高价，下一根开盘入场，2 ATR 固定止损，反向 20 根通道收盘退出。</p>
              <p>B：慢周期 SMA50/SMA200 定向，快周期 B0 均线回调 1–5 根内收回确认，固定前高止盈或跟踪止损。</p>
              <p>组合：A 要求整根慢线空闲，B 要求快线空闲；反向放弃，同向 A 优先。</p>
              <p>报告口径：胜率 = 净盈利笔数 / 闭合笔数；盈亏比 = 平均净盈利 / 平均净亏损绝对值；无样本时显示不可计算。</p>
            </CardContent>
          </Card>
        </div>
      )}

      {runId && (
        <Card>
          <CardHeader>
            <div className="flex flex-wrap items-center gap-2">
              <CardTitle>运行 {runId}</CardTitle>
              {detail && <Badge tone={STATUS_TONE[detail.status] ?? "muted"}>{STATUS_LABEL[detail.status] ?? detail.status}</Badge>}
              {detail && ["QUEUED", "RUNNING"].includes(detail.status) && (
                <Button size="sm" variant="outline" onClick={() => cancelMutation.mutate(runId)}>
                  取消
                </Button>
              )}
              {detail && ["SUCCEEDED", "CANCELLED", "FAILED"].includes(detail.status) && (
                <Button size="sm" variant="outline" onClick={() => rerunMutation.mutate(runId)}>
                  复制重跑
                </Button>
              )}
              <Button size="sm" variant="ghost" onClick={() => navigate(`/${market}/backtests`)}>
                关闭
              </Button>
            </div>
            <CardDescription>
              {detail?.fill_model} · 策略 {detail?.strategies?.join("+")} · 进度 {Math.round((detail?.progress ?? 0) * 100)}%
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {detailQuery.isLoading && <Skeleton className="h-32 w-full" />}
            {detail?.error && <Alert tone="destructive">{detail.error}</Alert>}
            {detail && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(detail.status) && (
              <div>
                <div className="h-2 w-full overflow-hidden rounded bg-[var(--muted)]">
                  <div className="h-full bg-[var(--primary)]" style={{ width: `${Math.round((detail.progress ?? 0) * 100)}%` }} />
                </div>
                <p className="mt-1 text-xs text-[var(--muted-fg)]">任务在服务端持续运行，关闭浏览器不影响结果。</p>
              </div>
            )}
            {detail?.status === "SUCCEEDED" && report && (
              <>
                <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
                  <Metric label="闭合交易" value={String(report.closed_trades)} />
                  <Metric label="胜率" value={report.win_rate === null ? "不可计算" : formatPercent(report.win_rate)} note={report.win_rate_note} />
                  <Metric label="实际盈亏比" value={report.payoff_ratio === null ? "不可计算" : formatNumber(report.payoff_ratio)} note={report.payoff_ratio_note} />
                  <Metric label="总净收益" value={formatNumber(report.total_net)} />
                  <Metric label="收益率" value={report.return_pct === null ? "—" : formatPercent(report.return_pct)} />
                </div>
                <Alert tone="warning">{report.disclaimer}</Alert>
                {report.equity_curve?.length > 0 && (
                  <div>
                    <p className="mb-1 text-xs font-medium text-[var(--muted-fg)]">净值曲线</p>
                    <EquityChart points={report.equity_curve} />
                  </div>
                )}
                <div>
                  <p className="mb-1 text-xs font-medium text-[var(--muted-fg)]">逐笔成交</p>
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>策略</TableHead>
                        <TableHead>入场</TableHead>
                        <TableHead>出场</TableHead>
                        <TableHead>数量</TableHead>
                        <TableHead>净收益</TableHead>
                        <TableHead>净R</TableHead>
                        <TableHead>原因</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {(report.trades ?? []).map((t: any, i: number) => (
                        <TableRow key={i}>
                          <TableCell>{t.strategy}</TableCell>
                          <TableCell className="num text-xs">{t.entry_at.slice(0, 16).replace("T", " ")} @ {formatNumber(t.entry_price)}</TableCell>
                          <TableCell className="num text-xs">{t.exit_at.slice(0, 16).replace("T", " ")} @ {formatNumber(t.exit_price)}</TableCell>
                          <TableCell className="num text-xs">{t.quantity}</TableCell>
                          <TableCell className="num text-xs">{formatNumber(t.net)}</TableCell>
                          <TableCell className="num text-xs">{t.net_r === null ? "—" : formatNumber(t.net_r, 3)}</TableCell>
                          <TableCell className="text-xs">{t.reason}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
                <div>
                  <p className="mb-1 text-xs font-medium text-[var(--muted-fg)]">回放时间线（前 50 条）</p>
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>序号</TableHead>
                        <TableHead>类型</TableHead>
                        <TableHead>时间</TableHead>
                        <TableHead>内容</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {(timelineQuery.data?.items ?? []).slice(0, 50).map((e: any) => (
                        <TableRow key={e.seq}>
                          <TableCell className="num text-xs">{e.seq}</TableCell>
                          <TableCell className="text-xs">{e.kind}</TableCell>
                          <TableCell className="num text-xs">{e.occurred_at ? formatTime(e.occurred_at, config.timezone) : "—"}</TableCell>
                          <TableCell className="max-w-xl truncate text-xs" title={JSON.stringify(e.payload)}>
                            {e.kind === "decision" ? `${e.payload.reason_code}${e.payload.selected_strategy ? " · " + e.payload.selected_strategy : ""}` : e.kind === "fill" ? `${e.payload.side} ${e.payload.quantity} @ ${e.payload.price}` : JSON.stringify(e.payload)}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              </>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  );
}

function Metric({ label, value, note }: { label: string; value: string; note?: string | null }) {
  return (
    <div className="rounded-md border border-[var(--border)] p-3">
      <p className="text-xs text-[var(--muted-fg)]">{label}</p>
      <p className="num text-lg font-semibold">{value}</p>
      {note && <p className="text-xs text-[var(--muted-fg)]">{note}</p>}
    </div>
  );
}

function DataPanel({ market, datasets, onChanged }: { market: "cn" | "crypto"; datasets: Dataset[]; onChanged: () => void }) {
  const { environment, accountId } = useMarket();
  const [file, setFile] = React.useState<File | null>(null);
  const [timeframe, setTimeframe] = React.useState(market === "cn" ? "1d" : "4h");
  const [result, setResult] = React.useState<any>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);

  const upload = async () => {
    if (!file) return;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const form = new FormData();
      form.append("file", file);
      form.append("timeframe", timeframe);
      form.append("timezone", "UTC");
      form.append("source", "sample");
      const job = await apiRequest<any>(`${marketPrefix(market)}/imports`, { method: "POST", body: form, environment, accountId });
      setResult(job);
    } catch (err: any) {
      setError(err.message || "上传失败");
    } finally {
      setBusy(false);
    }
  };

  const publish = async () => {
    if (!result) return;
    setBusy(true);
    setError(null);
    try {
      await apiRequest(`${marketPrefix(market)}/imports/${result.id}/publish`, { method: "POST", environment, accountId });
      onChanged();
      setResult({ ...result, status: "PUBLISHED" });
    } catch (err: any) {
      setError(err.message || "发布失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card>
        <CardHeader>
          <CardTitle>导入历史行情</CardTitle>
          <CardDescription>支持 CSV（instrument, open_at, close_at, open, high, low, close, volume）。同一文件重复提交不会重复导入。</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div className="flex flex-wrap gap-2">
            <a className="text-xs underline" href={`${marketPrefix(market)}/imports/template?timeframe=${timeframe}`} download>
              下载样例模板（260 根）
            </a>
          </div>
          <Field label="文件">
            <input type="file" accept=".csv,.txt" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          </Field>
          <Field label="周期">
            <Select value={timeframe} onChange={(e) => setTimeframe(e.target.value)}>
              {(market === "cn" ? ["1d", "60m"] : ["4h", "1h", "1d"]).map((tf) => (
                <option key={tf} value={tf}>
                  {tf}
                </option>
              ))}
            </Select>
          </Field>
          {error && <Alert tone="destructive">{error}</Alert>}
          {result && (
            <Alert tone={result.status === "VALIDATION_FAILED" ? "destructive" : "success"} title={`导入状态：${result.status}`}>
              共 {result.total_rows} 行，有效 {result.valid_rows} 行，错误 {result.error_count} 行。
              {result.status === "VALIDATION_FAILED" && " 请下载错误行清单修正后重新上传。"}
            </Alert>
          )}
          <div className="flex gap-2">
            <Button onClick={upload} disabled={!file || busy}>
              {busy ? "处理中…" : "上传并校验"}
            </Button>
            {result && result.status === "VALIDATED" && (
              <Button variant="outline" onClick={publish} disabled={busy}>
                确认发布快照
              </Button>
            )}
          </div>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>已发布快照</CardTitle>
          <CardDescription>不可变数据版本，修订会生成新清单并保留旧引用。</CardDescription>
        </CardHeader>
        <CardContent>
          {datasets.length === 0 ? (
            <Empty title="暂无快照" />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>ID</TableHead>
                  <TableHead>名称</TableHead>
                  <TableHead>周期</TableHead>
                  <TableHead>行数</TableHead>
                  <TableHead>区间</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {datasets.map((d) => (
                  <TableRow key={d.id}>
                    <TableCell className="num text-xs">{d.id}</TableCell>
                    <TableCell className="text-xs">{d.name}</TableCell>
                    <TableCell className="text-xs">{d.timeframe}</TableCell>
                    <TableCell className="num text-xs">{d.row_count}</TableCell>
                    <TableCell className="num text-xs">
                      {d.start_at?.slice(0, 10)} → {d.end_at?.slice(0, 10)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
