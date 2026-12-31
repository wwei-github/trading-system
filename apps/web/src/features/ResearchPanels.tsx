/** 研究增强面板：B 分支/退出互斥控件与时间线摘要（F34）、样本外与成本敏感性（F35）。 */
import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest, marketPrefix } from "@/api/client";
import { useMarket } from "@/app/market-context";
import { useScopedQueryKey } from "@/data/queries";
import { MARKET_CONFIG, formatNumber, formatPercent, formatTime } from "@/markets/config";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, Empty, Field, Input, Select, Skeleton } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

export const B_BRANCHES = ["B0", "B1", "B2", "B3"] as const;
export const B_MODES = ["fixed", "trail"] as const;

export const B_BRANCH_LABEL: Record<string, string> = {
  B0: "B0 均线回调",
  B1: "B1 突破回踩",
  B2: "B2 2B 假突破",
  B3: "B3 1-2-3 结构",
};

export const B_MODE_LABEL: Record<string, string> = {
  fixed: "fixed 固定前高止盈",
  trail: "trail 跟踪止损",
};

/** 单次运行只启用一个分支和一种退出（互斥单选）。 */
export function BBranchControls({
  branch,
  mode,
  onChange,
  disabled,
}: {
  branch: string;
  mode: string;
  onChange: (next: { branch: string; mode: string }) => void;
  disabled?: boolean;
}) {
  return (
    <div className="grid grid-cols-2 gap-2">
      <Field label="B 入场分支（互斥）">
        <div className="flex flex-wrap gap-2 text-xs">
          {B_BRANCHES.map((b) => (
            <label key={b} className="flex items-center gap-1">
              <input type="radio" name="b-branch" value={b} checked={branch === b} disabled={disabled} onChange={() => onChange({ branch: b, mode })} />
              {B_BRANCH_LABEL[b]}
            </label>
          ))}
        </div>
      </Field>
      <Field label="B 退出方式（互斥）">
        <div className="flex flex-wrap gap-2 text-xs">
          {B_MODES.map((m) => (
            <label key={m} className="flex items-center gap-1">
              <input type="radio" name="b-mode" value={m} checked={mode === m} disabled={disabled} onChange={() => onChange({ branch, mode: m })} />
              {B_MODE_LABEL[m]}
            </label>
          ))}
        </div>
      </Field>
    </div>
  );
}

/** 时间线事件摘要：分开展示摆动中心、确认时间、保护生效时间与移损生效根。 */
export function timelineSummary(ev: { kind: string; occurred_at?: string | null; payload: Record<string, any> }): string {
  const p = ev.payload || {};
  if (ev.kind === "b_signal") {
    return `B ${p.branch} / ${p.mode} · 阶段 ${p.stage ?? "—"} · 摆动中心 ${p.swing_center_at ?? p.swing_center ?? "—"} · 确认 ${p.confirmed_at ?? "—"}${p.experiment_only ? " · 实验配置" : ""}`;
  }
  if (ev.kind === "stop_moved") {
    return `止损 ${p.from} → ${p.to}${p.tightened_only ? "（只收紧）" : "（未收紧）"} · 摆动中心 ${p.swing_center ?? "—"} · 次根 ${p.effective_from_bar ?? "—"} 生效`;
  }
  if (ev.kind === "protection_active") {
    return `保护生效 · 止损 ${p.stop} · 生效 ${p.effective_at ?? "—"}`;
  }
  if (ev.kind === "decision") {
    return `${p.reason_code}${p.selected_strategy ? " · " + p.selected_strategy : ""}`;
  }
  if (ev.kind === "fill") {
    return `${p.side} ${p.quantity} @ ${p.price}${p.reason ? " · " + p.reason : ""}`;
  }
  return JSON.stringify(p);
}

export interface CostScenario {
  name: string;
  label?: string;
  fee_rate: string;
  min_fee: string;
  slippage: string;
}

export interface WindowSpec {
  name: string;
  role: string;
  start_at: string;
  end_exclusive: string;
}

/** 校验窗口：结束必须晚于开始；返回错误文案或 null。 */
export function validateWindows(windows: WindowSpec[]): string | null {
  for (const w of windows) {
    if (!w.name.trim()) return "窗口名称不能为空";
    const s = new Date(w.start_at).getTime();
    const e = new Date(w.end_exclusive).getTime();
    if (Number.isNaN(s) || Number.isNaN(e)) return `窗口 ${w.name} 时间格式非法`;
    if (e <= s) return `窗口 ${w.name} 结束时间必须晚于开始时间`;
  }
  const sorted = [...windows].sort((a, b) => new Date(a.start_at).getTime() - new Date(b.start_at).getTime());
  for (let i = 1; i < sorted.length; i++) {
    if (new Date(sorted[i].start_at).getTime() < new Date(sorted[i - 1].end_exclusive).getTime()) {
      return `窗口 ${sorted[i - 1].name} 与 ${sorted[i].name} 重叠，请调整`;
    }
  }
  return null;
}

export function defaultCostScenarios(market: "cn" | "crypto"): CostScenario[] {
  const base = market === "cn" ? { fee_rate: "0.0003", min_fee: "5", slippage: "0.01" } : { fee_rate: "0.001", min_fee: "0", slippage: "0.01" };
  return [
    { name: "base", label: "基础成本", ...base },
    { name: "double", label: "两倍成本", fee_rate: String(Number(base.fee_rate) * 2), min_fee: base.min_fee, slippage: String(Number(base.slippage) * 2) },
  ];
}

export function SensitivityPanel({ datasets, instruments }: { datasets: { id: string; name: string; timeframe: string; row_count: number; instruments: string[] }[]; instruments: { id: string; symbol: string; name: string }[] }) {
  const { market, environment, accountId } = useMarket();
  const config = MARKET_CONFIG[market];
  const qc = useQueryClient();
  const [datasetChoice, setDatasetChoice] = React.useState("");
  const [instrumentChoice, setInstrumentChoice] = React.useState("");
  const [initialCash, setInitialCash] = React.useState(market === "cn" ? "100000" : "10000");
  const [windows, setWindows] = React.useState<WindowSpec[]>([
    { name: "research", role: "research", start_at: "2024-01-01T00:00:00Z", end_exclusive: "2024-08-01T00:00:00Z" },
    { name: "oos", role: "oos", start_at: "2024-08-01T00:00:00Z", end_exclusive: "2024-12-01T00:00:00Z" },
  ]);
  const [scenarios, setScenarios] = React.useState<CostScenario[]>(() => defaultCostScenarios(market));
  const [error, setError] = React.useState<string | null>(null);
  const [selectedGroup, setSelectedGroup] = React.useState<string | null>(null);

  const activeDataset = datasets.find((d) => d.id === datasetChoice) ?? datasets[0];
  const availableInstruments = instruments.filter((i) => !activeDataset || activeDataset.instruments.length === 0 || activeDataset.instruments.includes(i.id));
  const activeInstrument = availableInstruments.find((i) => i.id === instrumentChoice) ?? availableInstruments[0];

  const groupsKey = useScopedQueryKey("backtest-groups");
  const groupsQuery = useQuery<{ items: any[] }>({
    queryKey: groupsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/backtest-groups`, { environment, accountId }),
  });
  const groups = groupsQuery.data?.items ?? [];
  const activeGroupId = selectedGroup ?? groups[0]?.id ?? null;
  const comparisonKey = useScopedQueryKey("backtest-group-comparison", { id: activeGroupId });
  const comparisonQuery = useQuery<any>({
    queryKey: comparisonKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/backtest-groups/${activeGroupId}/comparison`, { environment, accountId }),
    enabled: !!activeGroupId,
    refetchInterval: (q) => {
      const d = q.state.data as any;
      return d && d.status === "RUNNING" ? 1500 : false;
    },
  });

  const createMutation = useMutation({
    mutationFn: (payload: any) => apiRequest(`${marketPrefix(market)}/backtest-groups`, { method: "POST", body: payload, environment, accountId }),
    onSuccess: (g: any) => {
      setSelectedGroup(g.id);
      setError(null);
      qc.invalidateQueries({ queryKey: groupsKey });
    },
    onError: (e: any) => {
      const map: Record<string, string> = {
        WINDOW_OVERLAP: "窗口重叠：研究期、验证期与样本外不能重叠",
        INVALID_WINDOW: "时间窗口不合法",
        INVALID_COST_ASSUMPTIONS: "成本情景假设非法",
        DUPLICATE_COST_SCENARIO: "成本情景名称重复",
      };
      setError(map[e.code] ?? e.message);
    },
  });

  const submit = () => {
    if (!activeDataset || !activeInstrument) {
      setError("请先选择数据集与标的");
      return;
    }
    const windowError = validateWindows(windows);
    if (windowError) {
      setError(windowError);
      return;
    }
    for (const s of scenarios) {
      if (!s.name.trim()) {
        setError("成本情景名称不能为空");
        return;
      }
      if ([s.fee_rate, s.min_fee, s.slippage].some((v) => Number.isNaN(Number(v)) || Number(v) < 0)) {
        setError(`成本情景 ${s.name} 的费率、最低费用与滑点必须为非负数`);
        return;
      }
    }
    createMutation.mutate({
      dataset_id: activeDataset.id,
      instrument_id: activeInstrument.id,
      timeframes: { slow: activeDataset.timeframe, fast: config.fastTimeframe },
      initial_cash: { currency: config.currency, amount: initialCash },
      seed: 42,
      windows: windows.map((w) => ({ name: w.name, role: w.role, start_at: new Date(w.start_at).toISOString(), end_exclusive: new Date(w.end_exclusive).toISOString() })),
      cost_scenarios: scenarios.map((s) => ({ name: s.name, label: s.label ?? s.name, fee_rate: s.fee_rate, min_fee: s.min_fee, slippage: s.slippage })),
    });
  };

  const comparison = comparisonQuery.data;
  const rows = comparison?.rows ?? [];

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader>
          <CardTitle>样本外与成本敏感性</CardTitle>
          <CardDescription>
            按时间切段并保留预热，冻结参数后独立评价；记录每组成本假设与清单，不用样本外结果反向修改参数。窗口重叠会被拒绝。
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          {error && <Alert tone="destructive">{error}</Alert>}
          {datasets.length === 0 ? (
            <Alert tone="warning">还没有已发布的数据集，请先在「数据管理」导入并发布。</Alert>
          ) : (
            <>
              <div className="grid gap-2 md:grid-cols-4">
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
                    {availableInstruments.map((i) => (
                      <option key={i.id} value={i.id}>
                        {i.symbol} {i.name}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label={`初始资金（${config.currency}）`}>
                  <Input value={initialCash} onChange={(e) => setInitialCash(e.target.value)} inputMode="decimal" />
                </Field>
              </div>
              <div>
                <p className="mb-1 text-xs font-medium text-[var(--muted-fg)]">时间窗口（研究期 / 验证期 / 样本外）</p>
                {windows.map((w, idx) => (
                  <div key={idx} className="mb-2 grid gap-2 md:grid-cols-5">
                    <Field label="名称">
                      <Input value={w.name} onChange={(e) => setWindows(windows.map((x, i) => (i === idx ? { ...x, name: e.target.value } : x)))} />
                    </Field>
                    <Field label="角色">
                      <Select value={w.role} onChange={(e) => setWindows(windows.map((x, i) => (i === idx ? { ...x, role: e.target.value } : x)))}>
                        <option value="research">研究期</option>
                        <option value="validation">验证期</option>
                        <option value="oos">样本外</option>
                      </Select>
                    </Field>
                    <Field label="开始（含）">
                      <Input type="datetime-local" value={w.start_at.slice(0, 16)} onChange={(e) => setWindows(windows.map((x, i) => (i === idx ? { ...x, start_at: `${e.target.value}:00Z` } : x)))} />
                    </Field>
                    <Field label="结束（不含）">
                      <Input type="datetime-local" value={w.end_exclusive.slice(0, 16)} onChange={(e) => setWindows(windows.map((x, i) => (i === idx ? { ...x, end_exclusive: `${e.target.value}:00Z` } : x)))} />
                    </Field>
                    <div className="flex items-end">
                      <Button size="sm" variant="ghost" onClick={() => setWindows(windows.filter((_, i) => i !== idx))} disabled={windows.length <= 1}>
                        移除
                      </Button>
                    </div>
                  </div>
                ))}
                <Button size="sm" variant="outline" onClick={() => setWindows([...windows, { name: `w${windows.length}`, role: "validation", start_at: "2024-01-01T00:00:00Z", end_exclusive: "2024-06-01T00:00:00Z" }])}>
                  添加窗口
                </Button>
              </div>
              <div>
                <p className="mb-1 text-xs font-medium text-[var(--muted-fg)]">成本情景（费率 / 最低费用 / 滑点）</p>
                {scenarios.map((s, idx) => (
                  <div key={idx} className="mb-2 grid gap-2 md:grid-cols-5">
                    <Field label="名称">
                      <Input value={s.name} onChange={(e) => setScenarios(scenarios.map((x, i) => (i === idx ? { ...x, name: e.target.value } : x)))} />
                    </Field>
                    <Field label="费率">
                      <Input value={s.fee_rate} onChange={(e) => setScenarios(scenarios.map((x, i) => (i === idx ? { ...x, fee_rate: e.target.value } : x)))} />
                    </Field>
                    <Field label="最低费用">
                      <Input value={s.min_fee} onChange={(e) => setScenarios(scenarios.map((x, i) => (i === idx ? { ...x, min_fee: e.target.value } : x)))} />
                    </Field>
                    <Field label="滑点">
                      <Input value={s.slippage} onChange={(e) => setScenarios(scenarios.map((x, i) => (i === idx ? { ...x, slippage: e.target.value } : x)))} />
                    </Field>
                    <div className="flex items-end">
                      <Button size="sm" variant="ghost" onClick={() => setScenarios(scenarios.filter((_, i) => i !== idx))} disabled={scenarios.length <= 1}>
                        移除
                      </Button>
                    </div>
                  </div>
                ))}
                <Button size="sm" variant="outline" onClick={() => setScenarios([...scenarios, { name: `cost_${scenarios.length}`, fee_rate: "0.001", min_fee: "5", slippage: "0.03" }])}>
                  添加成本情景
                </Button>
              </div>
              <div>
                <Button onClick={submit} disabled={createMutation.isPending}>
                  {createMutation.isPending ? "提交中…" : `创建对照实验（${windows.length} 窗口 × ${scenarios.length} 成本）`}
                </Button>
              </div>
            </>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>对照结果</CardTitle>
          <CardDescription>同窗口且同成本情景才可直接比较；样本外独立评价，不计入研究期；未盈利情景完整列出。</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          {groups.length === 0 ? (
            <Empty title="暂无对照实验" description="创建样本外与成本情景实验后，这里会显示比较结果。" />
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <Select aria-label="选择实验" className="w-72" value={activeGroupId ?? ""} onChange={(e) => setSelectedGroup(e.target.value)}>
                  {groups.map((g) => (
                    <option key={g.id} value={g.id}>
                      {g.name} · {g.status} · {g.run_ids?.length ?? 0} 组
                    </option>
                  ))}
                </Select>
                {comparison && <Badge tone={comparison.status === "COMPLETED" ? "success" : comparison.status === "PARTIAL" ? "warning" : "default"}>{comparison.status}</Badge>}
                {comparison?.reproducible && <span className="text-xs text-[var(--muted-fg)]">可复现指纹 {String(comparison.reproducible).slice(0, 12)}</span>}
              </div>
              {comparisonQuery.isLoading ? (
                <Skeleton className="h-24 w-full" />
              ) : comparisonQuery.isError ? (
                <Alert tone="destructive">对照结果加载失败</Alert>
              ) : comparison && comparison.status !== "COMPLETED" ? (
                <Alert tone="warning">{comparison.notice}</Alert>
              ) : comparison ? (
                <>
                  {comparison.notice && <p className="text-xs text-[var(--muted-fg)]">{comparison.notice}</p>}
                  {comparison.window_summary?.length > 0 && (
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>窗口</TableHead>
                          <TableHead>角色</TableHead>
                          <TableHead>区间</TableHead>
                          <TableHead>样本数（根）</TableHead>
                          <TableHead>子实验</TableHead>
                          <TableHead>闭合交易</TableHead>
                          <TableHead>计入其他窗口</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {comparison.window_summary.map((w: any) => (
                          <TableRow key={w.name}>
                            <TableCell className="text-xs">{w.name}</TableCell>
                            <TableCell className="text-xs">{w.role === "research" ? "研究期" : w.role === "validation" ? "验证期" : "样本外"}</TableCell>
                            <TableCell className="num text-xs">
                              {w.start_at?.slice(0, 10)} → {w.end_exclusive?.slice(0, 10)}
                            </TableCell>
                            <TableCell className="num text-xs">{w.sample_bars}</TableCell>
                            <TableCell className="num text-xs">{w.variants}</TableCell>
                            <TableCell className="num text-xs">{w.closed_trades}</TableCell>
                            <TableCell className="text-xs">{w.counted_in_other_windows ? "是" : "否"}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  )}
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>变体</TableHead>
                        <TableHead>窗口</TableHead>
                        <TableHead>成本情景</TableHead>
                        <TableHead>样本数</TableHead>
                        <TableHead>闭合交易</TableHead>
                        <TableHead>胜率</TableHead>
                        <TableHead>净收益</TableHead>
                        <TableHead>盈利</TableHead>
                        <TableHead>可比对象</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {rows.map((row: any) => (
                        <TableRow key={row.run_id}>
                          <TableCell className="text-xs">{row.variant}</TableCell>
                          <TableCell className="text-xs">{row.window ?? "全区间"}</TableCell>
                          <TableCell className="text-xs">
                            {row.cost_scenario ?? "default"}
                            <span className="ml-1 text-[var(--muted-fg)]">
                              ({row.cost_assumptions?.fee_rate ?? "—"} / {row.cost_assumptions?.min_fee ?? "—"} / {row.cost_assumptions?.slippage ?? "—"})
                            </span>
                          </TableCell>
                          <TableCell className="num text-xs">{row.sample_bars ?? "—"}</TableCell>
                          <TableCell className="num text-xs">{row.closed_trades}</TableCell>
                          <TableCell className="num text-xs">{row.win_rate === null ? "不可计算" : formatPercent(row.win_rate)}</TableCell>
                          <TableCell className="num text-xs">{formatNumber(row.total_net)}</TableCell>
                          <TableCell>
                            <Badge tone={row.profitable === true ? "success" : row.profitable === false ? "destructive" : "muted"}>
                              {row.profitable === true ? "盈利" : row.profitable === false ? "未盈利" : "无交易"}
                            </Badge>
                          </TableCell>
                          <TableCell className="text-xs">{row.comparable_with?.length ? row.comparable_with.join("、") : "无可比"}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                  {comparison.non_comparable?.length > 0 && (
                    <Alert tone="warning" title="不可比项目">
                      {comparison.non_comparable.slice(0, 6).map((n: any) => `${n.variant}（${n.group}）`).join("；")}
                      {comparison.non_comparable.length > 6 ? ` 等 ${comparison.non_comparable.length} 项` : ""}
                    </Alert>
                  )}
                  <div>
                    <p className="mb-1 text-xs font-medium text-[var(--muted-fg)]">未盈利情景（{comparison.unprofitable?.length ?? 0}）</p>
                    {(comparison.unprofitable?.length ?? 0) === 0 ? (
                      <p className="text-xs text-[var(--muted-fg)]">全部情景均盈利</p>
                    ) : (
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead>变体</TableHead>
                            <TableHead>窗口</TableHead>
                            <TableHead>成本情景</TableHead>
                            <TableHead>闭合交易</TableHead>
                            <TableHead>净收益</TableHead>
                            <TableHead>原因</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {comparison.unprofitable.map((u: any, i: number) => (
                            <TableRow key={i}>
                              <TableCell className="text-xs">{u.variant}</TableCell>
                              <TableCell className="text-xs">{u.window ?? "全区间"}</TableCell>
                              <TableCell className="text-xs">{u.cost_scenario ?? "default"}</TableCell>
                              <TableCell className="num text-xs">{u.closed_trades}</TableCell>
                              <TableCell className="num text-xs">{formatNumber(u.total_net)}</TableCell>
                              <TableCell className="text-xs">{u.reason}</TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    )}
                  </div>
                  {comparison.manifest?.request_fingerprint && (
                    <p className="text-xs text-[var(--muted-fg)]">
                      清单：数据集 {comparison.manifest.dataset_id} · 种子 {comparison.manifest.seed} · 冻结版本 {Object.keys(comparison.manifest.version_checksums ?? {}).length} 个 · 指纹 {comparison.manifest.request_fingerprint}
                    </p>
                  )}
                </>
              ) : null}
            </>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

export function formatTimeSafe(iso: string | null | undefined, tz: string) {
  return iso ? formatTime(iso, tz) : "—";
}
