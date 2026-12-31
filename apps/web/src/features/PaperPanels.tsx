/** M3 模拟运行面板：行情连接、模拟账户与限额、部署、对账（F23/F24/F25/F28）。 */
import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest, marketPrefix, newIdempotencyKey, type Market } from "@/api/client";
import { useAuth, can } from "@/app/auth";
import { useMarket } from "@/app/market-context";
import { useScopedQueryKey } from "@/data/queries";
import { MARKET_CONFIG, formatNumber, formatTime } from "@/markets/config";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, AlertDialog, Empty, Field, Input, Select, Skeleton, Textarea } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

export interface FeedConnection {
  id: string;
  market: Market;
  name: string;
  kind: string;
  status: string;
  last_heartbeat_at: string | null;
  last_final_at: string | null;
  last_quote: { symbol?: string; price?: string; at?: string } | null;
  missing_ranges: { start_at?: string; end_at?: string }[];
  repair_tasks: { id: string; ranges: unknown[]; status: string; requested_by?: string; completed_at?: string }[];
  paused_new_positions: boolean;
  pause_reason: string | null;
  cursor: number;
}

export const FEED_STATUS_LABEL: Record<string, string> = {
  CONNECTED: "已连接",
  DISCONNECTED: "断流",
  MAINTENANCE: "维护/休市",
  REPAIRING: "修复中",
};

export function feedStatusTone(status: string, paused: boolean): "success" | "warning" | "destructive" | "muted" {
  if (status === "CONNECTED" && !paused) return "success";
  if (status === "MAINTENANCE") return "warning";
  if (status === "DISCONNECTED") return "destructive";
  if (status === "REPAIRING") return "warning";
  return "muted";
}

export function FeedPanel({ compact = false }: { compact?: boolean }) {
  const { market, environment, accountId } = useMarket();
  const { user } = useAuth();
  const config = MARKET_CONFIG[market];
  const qc = useQueryClient();
  const key = useScopedQueryKey("feeds");
  const query = useQuery<{ items: FeedConnection[] }>({
    queryKey: key,
    queryFn: () => apiRequest(`${marketPrefix(market)}/feeds`, { environment, accountId }),
  });
  const [error, setError] = React.useState<string | null>(null);
  const [message, setMessage] = React.useState<string | null>(null);
  const [repairingId, setRepairingId] = React.useState<string | null>(null);
  const repair = useMutation({
    mutationFn: (feedId: string) =>
      apiRequest(`${marketPrefix(market)}/feeds/${feedId}/repairs`, { method: "POST", body: {}, environment, accountId }),
    onSuccess: () => {
      setMessage("修复已完成，只恢复状态，不补发错过的计划");
      setError(null);
      qc.invalidateQueries({ queryKey: key });
    },
    onError: (e: any) => setError(e.message),
  });
  const feeds = query.data?.items ?? [];

  return (
    <Card>
      <CardHeader>
        <CardTitle>行情连接与缺口恢复</CardTitle>
        <CardDescription>最近定稿时间 {config.timezone}；断流时先暂停受影响标的新仓。</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error && <Alert tone="destructive">{error}</Alert>}
        {message && <Alert tone="success">{message}</Alert>}
        {query.isLoading ? (
          <Skeleton className="h-24 w-full" />
        ) : query.isError ? (
          <Alert tone="destructive">行情连接加载失败</Alert>
        ) : feeds.length === 0 ? (
          <Empty title="尚无行情连接" description="访问后系统会为当前市场建立样例行情连接。" />
        ) : (
          feeds.map((feed) => (
            <div key={feed.id} className="flex flex-col gap-2 rounded-md border border-[var(--border)] p-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-sm font-medium">{feed.name}</span>
                <Badge tone="outline">{feed.kind === "sample" ? "样例流" : "授权源"}</Badge>
                <Badge tone={feedStatusTone(feed.status, feed.paused_new_positions)}>
                  {FEED_STATUS_LABEL[feed.status] ?? feed.status}
                </Badge>
                {feed.paused_new_positions && <Badge tone="warning">新仓已暂停：{feed.pause_reason ?? "—"}</Badge>}
                {feed.status === "MAINTENANCE" && <span className="text-xs text-[var(--muted-fg)]">正常休市/维护不产生断流告警</span>}
              </div>
              <div className="grid gap-2 text-xs text-[var(--muted-fg)] md:grid-cols-4">
                <span>心跳 {formatTime(feed.last_heartbeat_at, config.timezone)}</span>
                <span>最近定稿 {formatTime(feed.last_final_at, config.timezone)}</span>
                <span>
                  最后报价 {feed.last_quote?.symbol ?? "—"} {feed.last_quote?.price ? formatNumber(feed.last_quote.price, config.priceDecimals) : "—"}
                </span>
                <span>序号 {feed.cursor}</span>
              </div>
              {feed.missing_ranges.length > 0 && (
                <div className="text-xs">
                  <span className="font-medium text-[var(--warning)]">缺失区间：</span>
                  {feed.missing_ranges.map((r, i) => (
                    <span key={i} className="mr-2">
                      {r.start_at?.slice(0, 16).replace("T", " ")} ~ {r.end_at?.slice(0, 16).replace("T", " ")}
                    </span>
                  ))}
                </div>
              )}
              {feed.repair_tasks.length > 0 && (
                <div className="text-xs text-[var(--muted-fg)]">
                  修复任务：{feed.repair_tasks.length} 个，最近状态 {feed.repair_tasks[feed.repair_tasks.length - 1].status}
                  {feed.repair_tasks[feed.repair_tasks.length - 1].completed_at
                    ? `（${formatTime(feed.repair_tasks[feed.repair_tasks.length - 1].completed_at, config.timezone)}）`
                    : ""}
                </div>
              )}
              {can(user, "reconcile") && feed.status !== "CONNECTED" && (
                <div>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setRepairingId(feed.id);
                      repair.mutate(feed.id);
                    }}
                    disabled={repair.isPending && repairingId === feed.id}
                  >
                    请求缺口修复
                  </Button>
                </div>
              )}
            </div>
          ))
        )}
        {!compact && (
          <p className="text-xs text-[var(--muted-fg)]">定稿通道与盘中保护报价独立；修复只恢复状态，不补发错过的计划。</p>
        )}
      </CardContent>
    </Card>
  );
}

export interface Limits {
  max_account_risk: string;
  max_single_risk: string;
  max_position_pct?: string;
  max_orders_per_day?: string;
  slippage?: string;
  quote_max_age_seconds?: string;
  plan_ttl_seconds?: string;
}

export const LIMIT_FIELDS: { key: keyof Limits; label: string; hint?: string }[] = [
  { key: "max_account_risk", label: "账户可用风险" },
  { key: "max_single_risk", label: "单笔风险上限" },
  { key: "max_position_pct", label: "单标的最大仓位比例" },
  { key: "max_orders_per_day", label: "每日最大委托数" },
  { key: "slippage", label: "滑点" },
  { key: "quote_max_age_seconds", label: "报价时效（秒）" },
  { key: "plan_ttl_seconds", label: "计划有效期（秒）" },
];

/** 计算限额前后差异，供确认框展示。 */
export function diffLimits(before: Limits, after: Limits): { key: string; label: string; before: string; after: string }[] {
  const out: { key: string; label: string; before: string; after: string }[] = [];
  for (const field of LIMIT_FIELDS) {
    const b = before[field.key];
    const a = after[field.key];
    if (a !== undefined && String(a) !== String(b ?? "")) {
      out.push({ key: field.key, label: field.label, before: String(b ?? "—"), after: String(a) });
    }
  }
  return out;
}

interface AccountSummary {
  id: string;
  name: string;
  currency: string;
  paused: boolean;
  initial_cash: string;
  limits_version: number;
}

export function PaperAccountPanel() {
  const { market, environment, accountId } = useMarket();
  const { user } = useAuth();
  const config = MARKET_CONFIG[market];
  const qc = useQueryClient();
  const [error, setError] = React.useState<string | null>(null);
  const [message, setMessage] = React.useState<string | null>(null);
  const [name, setName] = React.useState("");
  const [initialCash, setInitialCash] = React.useState(market === "cn" ? "1000000" : "100000");
  const [editing, setEditing] = React.useState(false);
  const [draft, setDraft] = React.useState<Limits | null>(null);
  const [reason, setReason] = React.useState("");
  const [reauth, setReauth] = React.useState(false);
  const [confirmOpen, setConfirmOpen] = React.useState(false);
  const idemRef = React.useRef(newIdempotencyKey());

  const accountsKey = useScopedQueryKey("accounts");
  const accountsQuery = useQuery<AccountSummary[]>({
    queryKey: accountsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts`, { environment, accountId }),
  });
  const accounts = accountsQuery.data ?? [];
  const current = accounts.find((a) => a.id === accountId) ?? accounts[0];

  const limitsKey = useScopedQueryKey("limits", { account: current?.id });
  const limitsQuery = useQuery<{ account_id: string; limits: Limits; version: number }>({
    queryKey: limitsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts/${current!.id}/limits`, { environment, accountId: current!.id }),
    enabled: !!current,
  });

  const createMutation = useMutation({
    mutationFn: (payload: { name: string; initial_cash: string }) =>
      apiRequest(`${marketPrefix(market)}/paper-accounts`, {
        method: "POST",
        body: payload,
        environment,
        accountId,
        idempotencyKey: idemRef.current,
      }),
    onSuccess: (acc: any) => {
      setMessage(`模拟账户已就绪：${acc.name}（${acc.currency}）`);
      setError(null);
      idemRef.current = newIdempotencyKey();
      qc.invalidateQueries({ queryKey: accountsKey });
    },
    onError: (e: any) => setError(e.message),
  });

  const updateMutation = useMutation({
    mutationFn: (payload: { limits: Limits; version: number; reason: string; reauthenticate: boolean }) =>
      apiRequest(`${marketPrefix(market)}/accounts/${current!.id}/limits`, {
        method: "PUT",
        body: payload,
        environment,
        accountId: current!.id,
      }),
    onSuccess: () => {
      setMessage("限额已更新，旧版本提交将被拒绝");
      setError(null);
      setEditing(false);
      setConfirmOpen(false);
      setReauth(false);
      qc.invalidateQueries({ queryKey: limitsKey });
      qc.invalidateQueries({ queryKey: accountsKey });
    },
    onError: (e: any) => {
      setConfirmOpen(false);
      setError(e.code === "VERSION_CONFLICT" ? "版本冲突，请刷新后重试" : e.message);
    },
  });

  const limits = limitsQuery.data?.limits;
  const diff = limits && draft ? diffLimits(limits, draft) : [];

  return (
    <Card>
      <CardHeader>
        <CardTitle>模拟账户与风控限额</CardTitle>
        <CardDescription>
          {config.label} · 计价单位 {config.currency} · 初始资金与限额按市场隔离；提额需重新认证并记录审计。
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error && <Alert tone="destructive">{error}</Alert>}
        {message && <Alert tone="success">{message}</Alert>}
        {can(user, "manage_account") && (
          <div className="flex flex-wrap items-end gap-2">
            <Field label="账户名称" className="w-48">
              <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="例如 A股模拟一号" />
            </Field>
            <Field label={`初始资金（${config.currency}）`} className="w-44">
              <Input value={initialCash} onChange={(e) => setInitialCash(e.target.value)} inputMode="decimal" />
            </Field>
            <Button
              onClick={() => createMutation.mutate({ name, initial_cash: initialCash })}
              disabled={!name.trim() || createMutation.isPending}
            >
              创建模拟账户
            </Button>
          </div>
        )}
        {accountsQuery.isLoading ? (
          <Skeleton className="h-16 w-full" />
        ) : !current ? (
          <Empty title="当前市场尚无模拟账户" description="管理员可在此创建模拟账户并设置初始资产与限额。" />
        ) : (
          <>
            <div className="grid gap-2 text-sm md:grid-cols-4">
              <div>
                <p className="text-xs text-[var(--muted-fg)]">账户</p>
                <p className="font-medium">{current.name}</p>
              </div>
              <div>
                <p className="text-xs text-[var(--muted-fg)]">初始资金</p>
                <p className="num">{formatNumber(current.initial_cash, 2)} {current.currency}</p>
              </div>
              <div>
                <p className="text-xs text-[var(--muted-fg)]">限额版本</p>
                <p className="num">v{current.limits_version}</p>
              </div>
              <div>
                <p className="text-xs text-[var(--muted-fg)]">状态</p>
                <Badge tone={current.paused ? "warning" : "success"}>{current.paused ? "已暂停新仓" : "运行中"}</Badge>
              </div>
            </div>
            {limitsQuery.isLoading ? (
              <Skeleton className="h-24 w-full" />
            ) : limits ? (
              <div className="flex flex-col gap-2">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>限额项</TableHead>
                      <TableHead>当前值</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {LIMIT_FIELDS.map((f) => (
                      <TableRow key={f.key}>
                        <TableCell className="text-xs">{f.label}</TableCell>
                        <TableCell className="num text-xs">{limits[f.key] ?? "—"}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
                {!editing ? (
                  can(user, "manage_limits") && (
                    <div>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => {
                          setDraft({ ...limits });
                          setReason("");
                          setReauth(false);
                          setEditing(true);
                          setMessage(null);
                          setError(null);
                        }}
                      >
                        调整限额
                      </Button>
                    </div>
                  )
                ) : (
                  <div className="flex flex-col gap-2 rounded-md border border-[var(--border)] p-3">
                    <div className="grid gap-2 md:grid-cols-3">
                      {LIMIT_FIELDS.map((f) => (
                        <Field key={f.key} label={f.label}>
                          <Input
                            value={draft?.[f.key] ?? ""}
                            onChange={(e) => setDraft({ ...(draft as Limits), [f.key]: e.target.value })}
                          />
                        </Field>
                      ))}
                    </div>
                    <Field label="调整原因">
                      <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="说明为何调整限额" />
                    </Field>
                    <label className="flex items-center gap-2 text-xs">
                      <input type="checkbox" checked={reauth} onChange={(e) => setReauth(e.target.checked)} />
                      我已重新确认身份，同意按新限额执行（高风险调整需二次确认）
                    </label>
                    <div className="flex gap-2">
                      <Button
                        size="sm"
                        onClick={() => {
                          if (!reauth) {
                            setError("请先勾选重新认证确认");
                            return;
                          }
                          if (diff.length === 0) {
                            setError("没有变更的限额项");
                            return;
                          }
                          setError(null);
                          setConfirmOpen(true);
                        }}
                      >
                        提交变更
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => { setEditing(false); setDraft(null); }}>
                        取消
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            ) : limitsQuery.isError ? (
              <Alert tone="destructive">限额加载失败</Alert>
            ) : null}
          </>
        )}
      </CardContent>
      <AlertDialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        title="确认调整风控限额"
        description={
          <div className="flex flex-col gap-2">
            <p>市场 {config.label} · 账户 {current?.name} · 版本 v{limitsQuery.data?.version}</p>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>限额项</TableHead>
                  <TableHead>调整前</TableHead>
                  <TableHead>调整后</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {diff.map((d) => (
                  <TableRow key={d.key}>
                    <TableCell className="text-xs">{d.label}</TableCell>
                    <TableCell className="num text-xs">{d.before}</TableCell>
                    <TableCell className="num text-xs text-[var(--warning)]">{d.after}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <p className="text-xs">原因：{reason || "（未填写）"}</p>
          </div>
        }
        confirmLabel="确认调整"
        destructive
        onConfirm={() => {
          if (!draft || !limitsQuery.data || !current) return;
          updateMutation.mutate({
            limits: draft,
            version: limitsQuery.data.version,
            reason,
            reauthenticate: reauth,
          });
        }}
      />
    </Card>
  );
}

export interface Deployment {
  id: string;
  market: string;
  account_id: string;
  name: string;
  instruments: string[];
  strategy_versions: Record<string, string>;
  portfolio_version: string | null;
  status: string;
  effective_at: string | null;
  version: number;
  rollback_of: string | null;
  checks: Record<string, boolean>;
  started_at: string | null;
  environment?: string;
  connection_id?: string | null;
  limits_version?: number | null;
  approval?: Record<string, any>;
}

export const DEPLOYMENT_STATUS_LABEL: Record<string, string> = {
  PAUSED: "暂停",
  WARMING: "预热中",
  RUNNING: "运行中",
  BLOCKED: "阻断",
  STOPPED: "已停止",
};

export function DeploymentPanel() {
  const { market, environment, accountId } = useMarket();
  const { user } = useAuth();
  const qc = useQueryClient();
  const [error, setError] = React.useState<string | null>(null);
  const [message, setMessage] = React.useState<string | null>(null);
  const [instrumentText, setInstrumentText] = React.useState("");
  const [depAccount, setDepAccount] = React.useState(accountId ?? "");

  const key = useScopedQueryKey("deployments");
  const query = useQuery<{ items: Deployment[] }>({
    queryKey: key,
    queryFn: () => apiRequest(`${marketPrefix(market)}/deployments`, { environment, accountId }),
  });
  const accountsQuery = useQuery<AccountSummary[]>({
    queryKey: useScopedQueryKey("accounts"),
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts`, { environment, accountId }),
  });
  const versionsQuery = useQuery<{ items: any[] }>({
    queryKey: useScopedQueryKey("strategy-versions"),
    queryFn: () => apiRequest(`${marketPrefix(market)}/strategy-versions`, { environment, accountId }),
  });
  const accounts = accountsQuery.data ?? [];
  const versions = (versionsQuery.data?.items ?? []).filter((v) => v.status === "FROZEN");
  const [versionsChoice, setVersionsChoice] = React.useState<Record<string, string>>({});
  const activeAccount = depAccount || accounts[0]?.id || "";

  const refresh = () => {
    qc.invalidateQueries({ queryKey: key });
    qc.invalidateQueries({ queryKey: useScopedQueryKey("overview") });
  };
  const createMutation = useMutation({
    mutationFn: (payload: any) => apiRequest(`${marketPrefix(market)}/deployments`, { method: "POST", body: payload, environment, accountId }),
    onSuccess: (dep: any) => {
      setMessage(`部署已创建并保持暂停（${dep.name}），检查通过后启动`);
      setError(null);
      refresh();
    },
    onError: (e: any) => setError(e.code === "DEPLOYMENT_CONFLICT" ? "同一账户同一标的同时只能有一个有效部署" : e.message),
  });
  const startMutation = useMutation({
    mutationFn: (id: string) => apiRequest(`${marketPrefix(market)}/deployments/${id}/start`, { method: "POST", body: {}, environment, accountId }),
    onSuccess: () => {
      setMessage("部署检查通过，已启动");
      setError(null);
      refresh();
    },
    onError: (e: any) => setError(e.code === "PRECHECK_FAILED" ? "部署检查未通过，保持暂停" : e.message),
  });
  const rollbackMutation = useMutation({
    mutationFn: (id: string) => apiRequest(`${marketPrefix(market)}/deployments/${id}/rollback`, { method: "POST", body: {}, environment, accountId }),
    onSuccess: () => {
      setMessage("已回滚：旧部署停止，新部署保持暂停，仅影响新计划");
      setError(null);
      refresh();
    },
    onError: (e: any) => setError(e.message),
  });
  const deployments = query.data?.items ?? [];

  const submit = () => {
    if (!activeAccount) {
      setError("请先创建并选择模拟账户");
      return;
    }
    const instruments = instrumentText.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
    if (instruments.length === 0) {
      setError("请填写标的池（代码或永久 ID，逗号分隔）");
      return;
    }
    const chosen: Record<string, string> = {};
    for (const s of ["A", "B", "PORTFOLIO"]) {
      if (versionsChoice[s]) chosen[s] = versionsChoice[s];
    }
    createMutation.mutate({ account_id: activeAccount, instruments, strategy_versions: Object.keys(chosen).length ? chosen : undefined });
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle>策略部署与在线决策</CardTitle>
        <CardDescription>选择账户、标的池与已冻结策略版本；部署默认暂停，检查通过后才能启动；回滚只影响新计划。</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error && <Alert tone="destructive">{error}</Alert>}
        {message && <Alert tone="success">{message}</Alert>}
        {can(user, "manage_deployment") && (
          <div className="grid gap-2 rounded-md border border-[var(--border)] p-3 md:grid-cols-4">
            <Field label="账户">
              <Select value={activeAccount} onChange={(e) => setDepAccount(e.target.value)}>
                <option value="">选择账户</option>
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name} ({a.currency})
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="标的池" className="md:col-span-2">
              <Input value={instrumentText} onChange={(e) => setInstrumentText(e.target.value)} placeholder="例如 600519, 000001" />
            </Field>
            <Field label="生效时刻">
              <Input type="datetime-local" disabled title="立即生效（部署默认暂停）" />
            </Field>
            {(["A", "B", "PORTFOLIO"] as const).map((s) => (
              <Field key={s} label={`${s === "PORTFOLIO" ? "组合" : s} 冻结版本`}>
                <Select value={versionsChoice[s] ?? ""} onChange={(e) => setVersionsChoice({ ...versionsChoice, [s]: e.target.value })}>
                  <option value="">默认最新</option>
                  {versions
                    .filter((v) => v.strategy === s)
                    .map((v) => (
                      <option key={v.id} value={v.id}>
                        {v.name} v{v.version}
                      </option>
                    ))}
                </Select>
              </Field>
            ))}
            <div className="flex items-end">
              <Button onClick={submit} disabled={createMutation.isPending}>
                创建部署（暂停）
              </Button>
            </div>
          </div>
        )}
        {query.isLoading ? (
          <Skeleton className="h-24 w-full" />
        ) : deployments.length === 0 ? (
          <Empty title="暂无部署" description="管理员创建部署后，这里会显示预检结果与运行状态。" />
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>名称</TableHead>
                <TableHead>账户</TableHead>
                <TableHead>标的</TableHead>
                <TableHead>状态</TableHead>
                <TableHead>检查结果</TableHead>
                <TableHead>版本</TableHead>
                <TableHead>操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {deployments.map((d) => (
                <TableRow key={d.id}>
                  <TableCell className="text-xs">
                    {d.name}
                    {d.rollback_of && <Badge tone="outline" className="ml-1">回滚</Badge>}
                  </TableCell>
                  <TableCell className="text-xs">{accounts.find((a) => a.id === d.account_id)?.name ?? d.account_id}</TableCell>
                  <TableCell className="text-xs">{d.instruments.join(", ")}</TableCell>
                  <TableCell>
                    <Badge tone={d.status === "RUNNING" ? "success" : d.status === "STOPPED" ? "muted" : "warning"}>
                      {DEPLOYMENT_STATUS_LABEL[d.status] ?? d.status}
                    </Badge>
                  </TableCell>
                  <TableCell className="text-xs">
                    {d.checks?.passed ? (
                      <Badge tone="success">通过</Badge>
                    ) : (
                      <span className="text-[var(--warning)]">
                        {Object.entries(d.checks ?? {})
                          .filter(([k, v]) => k !== "passed" && v === false)
                          .map(([k]) => CHECK_LABEL[k] ?? k)
                          .join("、") || "未检查"}
                      </span>
                    )}
                  </TableCell>
                  <TableCell className="num text-xs">v{d.version}</TableCell>
                  <TableCell className="flex gap-1">
                    {can(user, "manage_deployment") && d.status === "PAUSED" && (
                      <Button size="sm" onClick={() => startMutation.mutate(d.id)} disabled={startMutation.isPending}>
                        启动
                      </Button>
                    )}
                    {can(user, "manage_deployment") && d.status === "RUNNING" && (
                      <Button size="sm" variant="outline" onClick={() => rollbackMutation.mutate(d.id)} disabled={rollbackMutation.isPending}>
                        回滚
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
  );
}

const CHECK_LABEL: Record<string, string> = {
  account_active: "账户未激活",
  limits_configured: "限额未配置",
  feed_connected: "行情未连接",
  data_coverage: "数据覆盖不足",
  warmup: "预热不足",
  reconciled: "对账存在差异",
};

export interface Reconciliation {
  id: string;
  account_id: string;
  status: string;
  trigger: string;
  differences: { type: string; instrument_id?: string; system?: string; external?: string; exception_id?: string; client_order_id?: string }[];
  snapshot_before: any;
  snapshot_after: any;
  resolved: boolean;
  resolution_note: string | null;
  created_at: string;
}

export function ReconcilePanel() {
  const { market, environment, accountId } = useMarket();
  const { user } = useAuth();
  const config = MARKET_CONFIG[market];
  const qc = useQueryClient();
  const [error, setError] = React.useState<string | null>(null);
  const [message, setMessage] = React.useState<string | null>(null);
  const [selected, setSelected] = React.useState<string | null>(null);
  const [note, setNote] = React.useState("");

  const accountsQuery = useQuery<AccountSummary[]>({
    queryKey: useScopedQueryKey("accounts"),
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts`, { environment, accountId }),
  });
  const accounts = accountsQuery.data ?? [];
  const current = accounts.find((a) => a.id === accountId) ?? accounts[0];

  const key = useScopedQueryKey("reconciliations", { account: current?.id });
  const query = useQuery<{ items: Reconciliation[] }>({
    queryKey: key,
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts/${current!.id}/reconciliations`, { environment, accountId: current!.id }),
    enabled: !!current,
  });
  const runMutation = useMutation({
    mutationFn: () => apiRequest(`${marketPrefix(market)}/accounts/${current!.id}/reconciliations`, { method: "POST", body: { trigger: "manual" }, environment, accountId: current!.id }),
    onSuccess: (rec: any) => {
      setMessage(rec.status === "MATCHED" ? "对账一致" : `发现 ${rec.differences.length} 项差异，已冻结新增风险`);
      setError(null);
      qc.invalidateQueries({ queryKey: key });
    },
    onError: (e: any) => setError(e.message),
  });
  const resolveMutation = useMutation({
    mutationFn: ({ id, note }: { id: string; note: string }) =>
      apiRequest(`${marketPrefix(market)}/reconciliations/${id}/resolve`, { method: "POST", body: { note }, environment, accountId: current!.id }),
    onSuccess: () => {
      setMessage("差异已标记解决");
      setError(null);
      setSelected(null);
      setNote("");
      qc.invalidateQueries({ queryKey: key });
    },
    onError: (e: any) => setError(e.message),
  });
  const items = query.data?.items ?? [];
  const active = items.find((r) => r.id === selected);

  return (
    <Card>
      <CardHeader>
        <CardTitle>对账与异常恢复</CardTitle>
        <CardDescription>核对资金、持仓与挂单；差异未解决前冻结新增风险，页面不直接修改余额。</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error && <Alert tone="destructive">{error}</Alert>}
        {message && <Alert tone="success">{message}</Alert>}
        {!current ? (
          <Empty title="尚未选择账户" description="请先在顶栏选择模拟账户。" />
        ) : (
          <>
            <div className="flex items-center gap-2">
              {can(user, "reconcile") && (
                <Button size="sm" onClick={() => runMutation.mutate()} disabled={runMutation.isPending}>
                  重新对账
                </Button>
              )}
              <span className="text-xs text-[var(--muted-fg)]">账户 {current.name}</span>
            </div>
            {query.isLoading ? (
              <Skeleton className="h-20 w-full" />
            ) : items.length === 0 ? (
              <Empty title="尚未对账" description="点击重新对账，系统会核对资金、持仓与挂单。" />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>时间</TableHead>
                    <TableHead>触发</TableHead>
                    <TableHead>状态</TableHead>
                    <TableHead>差异数</TableHead>
                    <TableHead>异常编号</TableHead>
                    <TableHead>处置</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {items.map((r) => (
                    <TableRow key={r.id} className="cursor-pointer" onClick={() => setSelected(r.id === selected ? null : r.id)}>
                      <TableCell className="text-xs">{formatTime(r.created_at, config.timezone)}</TableCell>
                      <TableCell className="text-xs">{r.trigger}</TableCell>
                      <TableCell>
                        <Badge tone={r.status === "MATCHED" ? "success" : r.resolved ? "muted" : "destructive"}>
                          {r.status === "MATCHED" ? "一致" : r.resolved ? "已解决" : "差异"}
                        </Badge>
                      </TableCell>
                      <TableCell className="num text-xs">{r.differences.length}</TableCell>
                      <TableCell className="text-xs">{r.differences.map((d) => d.exception_id).filter(Boolean).join(", ") || "—"}</TableCell>
                      <TableCell className="text-xs">{r.resolution_note ?? "—"}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
            {active && (
              <div className="flex flex-col gap-2 rounded-md border border-[var(--border)] p-3">
                <p className="text-xs font-medium">差异清单（{active.id}）</p>
                {active.differences.length === 0 ? (
                  <p className="text-xs text-[var(--muted-fg)]">无差异</p>
                ) : (
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>类型</TableHead>
                        <TableHead>对象</TableHead>
                        <TableHead>系统</TableHead>
                        <TableHead>外部</TableHead>
                        <TableHead>异常编号</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {active.differences.map((d, i) => (
                        <TableRow key={i}>
                          <TableCell className="text-xs">{d.type}</TableCell>
                          <TableCell className="text-xs">{d.instrument_id ?? d.client_order_id ?? "—"}</TableCell>
                          <TableCell className="num text-xs">{d.system ?? "—"}</TableCell>
                          <TableCell className="num text-xs">{d.external ?? "—"}</TableCell>
                          <TableCell className="text-xs">{d.exception_id ?? "—"}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
                <div className="grid gap-2 md:grid-cols-2">
                  <div>
                    <p className="text-xs font-medium text-[var(--muted-fg)]">对账前快照</p>
                    <pre className="max-h-40 overflow-auto rounded bg-[var(--muted)] p-2 text-xs">{JSON.stringify(active.snapshot_before, null, 2)}</pre>
                  </div>
                  <div>
                    <p className="text-xs font-medium text-[var(--muted-fg)]">对账后快照</p>
                    <pre className="max-h-40 overflow-auto rounded bg-[var(--muted)] p-2 text-xs">{JSON.stringify(active.snapshot_after, null, 2)}</pre>
                  </div>
                </div>
                {!active.resolved && active.differences.length > 0 && can(user, "reconcile") && (
                  <div className="flex flex-wrap items-end gap-2">
                    <Field label="人工处置说明" className="flex-1">
                      <Textarea value={note} onChange={(e) => setNote(e.target.value)} placeholder="说明差异原因与处置方式" />
                    </Field>
                    <Button
                      size="sm"
                      onClick={() => resolveMutation.mutate({ id: active.id, note })}
                      disabled={!note.trim() || resolveMutation.isPending}
                    >
                      标记已解决
                    </Button>
                  </div>
                )}
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
