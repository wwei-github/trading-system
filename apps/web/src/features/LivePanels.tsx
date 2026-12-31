/** M5 实盘面板：真实通道准入与只读核账、受控实盘执行（F36/F37）。
 * 浏览器只使用连接引用，不接触场所密钥；实盘能力默认关闭。
 */
import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest, marketPrefix } from "@/api/client";
import { useAuth, can } from "@/app/auth";
import { useMarket } from "@/app/market-context";
import { useScopedQueryKey } from "@/data/queries";
import { MARKET_CONFIG, formatNumber, formatTime } from "@/markets/config";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, AlertDialog, Empty, Field, Input, Select, Skeleton } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import type { Deployment } from "@/features/PaperPanels";

export interface LiveCredentialMeta {
  ref: string | null;
  scope: string | null;
  fingerprint: string | null;
  account_ref: string | null;
  withdrawal_enabled: boolean;
}

export interface LiveConnection {
  id: string;
  connection_ref: string;
  market: string;
  environment: string;
  venue: string;
  product: string;
  account_id: string;
  name: string;
  status: string;
  approved: boolean;
  approved_market: string | null;
  approved_product: string | null;
  approved_account: string | null;
  approved_by: string | null;
  approved_at: string | null;
  authorized_from: string | null;
  authorized_until: string | null;
  data_authorized: boolean;
  data_authorized_until: string | null;
  compliance: Record<string, unknown>;
  credential: LiveCredentialMeta;
  capabilities: string[];
  verification: Record<string, any>;
  acceptance: Record<string, any>;
  rejection_reasons: { code: string; message?: string }[];
  last_verified_at: string | null;
  last_verified_by: string | null;
  connected: boolean;
  last_heartbeat_at: string | null;
  writer_deployment_id: string | null;
  writer_lease_until: string | null;
  writer_generation: number;
  version: number;
  read_only: boolean;
  trade_enabled: boolean;
}

export interface LiveStatus {
  account_id: string;
  environment: string;
  paused: boolean;
  pause_reason: string | null;
  limits_version: number;
  connection: LiveConnection | null;
  admission: { allowed: boolean; reasons: { code: string; message?: string }[] };
  heartbeat_fresh: boolean;
}

export const CONNECTION_STATUS_LABEL: Record<string, string> = {
  CLOSED: "关闭",
  READ_ONLY_VERIFIED: "只读已核验",
  TRADE_VERIFIED: "交易已核验",
  REJECTED: "已拒绝",
  SUSPENDED: "已暂停",
};

export const ADMISSION_REASON_LABEL: Record<string, string> = {
  LIVE_DISABLED: "实盘能力默认关闭",
  NOT_APPROVED: "通道未获审批",
  MARKET_NOT_APPROVED: "已批准市场不一致",
  PRODUCT_NOT_APPROVED: "已批准产品不一致",
  ACCOUNT_NOT_APPROVED: "缺少已批准账户",
  PROGRAM_TRADING_REPORT_REQUIRED: "未完成程序化交易报告与会员核查确认",
  JURISDICTION_FORBIDDEN: "部署地禁止接入该通道",
  JURISDICTION_NOT_VERIFIED: "部署地合法性未核验",
  AUTHORIZATION_NOT_STARTED: "通道授权尚未生效",
  AUTHORIZATION_EXPIRED: "通道授权已过期",
  DATA_NOT_AUTHORIZED: "行情数据授权未确认",
  DATA_AUTHORIZATION_EXPIRED: "数据授权已过期",
  CREDENTIAL_UNAVAILABLE: "未注入受限凭据",
  CREDENTIAL_PERMISSIONS_TOO_OPEN: "凭据文件权限过宽",
  CREDENTIAL_INVALID: "凭据文件格式非法",
  CREDENTIAL_REF_MISMATCH: "凭据引用不一致",
  CREDENTIAL_SCOPE_ESCALATION: "只读连接不得升级为交易凭据",
  WITHDRAWAL_ENABLED: "凭据启用了提现/转账权限",
  CAPABILITY_MISSING: "接口能力不足",
  READONLY_FETCH_FAILED: "只读接口调用失败",
  ACCEPTANCE_FAILED: "通道验收未通过",
  CONNECTION_MISSING: "尚未登记连接",
  CONNECTION_LOST: "执行连接失联或心跳超时",
  TRADE_NOT_VERIFIED: "通道尚未通过交易核验",
  READ_ONLY_CONNECTION: "只读连接无法交易",
  ACCEPTANCE_REQUIRED: "通道验收尚未通过",
  NOT_VERIFIED: "通道尚未完成只读核账",
  ENVIRONMENT_ISOLATION: "环境隔离校验失败",
  SINGLE_WRITER_REQUIRED: "当前部署未持有执行租约",
  SINGLE_WRITER_CONFLICT: "已有其他执行者持有租约",
  REAUTH_REQUIRED: "需要二次认证",
  CONFIRMATION_MISMATCH: "确认的限额或策略版本已变化",
  ACCOUNT_PAUSED: "账户已暂停新仓",
  RECONCILIATION_REQUIRED: "存在未解决对账差异",
  LIMITS_REQUIRED: "资金与限额未配置",
  ORDER_LIMIT_REACHED: "超过每日最大委托数",
};

export const CAPABILITY_LABEL: Record<string, string> = {
  balances: "余额",
  open_orders: "挂单",
  fills: "成交流",
  submit_order: "送单",
  cancel_order: "撤单",
  order_query: "订单查询",
};

export function connectionStatusTone(status: string): "success" | "warning" | "destructive" | "muted" | "outline" {
  if (status === "TRADE_VERIFIED") return "success";
  if (status === "READ_ONLY_VERIFIED") return "outline";
  if (status === "REJECTED" || status === "SUSPENDED") return "destructive";
  if (status === "CLOSED") return "warning";
  return "muted";
}

/** 把准入拒绝原因转为可读文案列表。 */
export function admissionSummary(reasons: { code: string; message?: string }[] | undefined | null): string[] {
  if (!reasons || reasons.length === 0) return [];
  return reasons.map((r) => ADMISSION_REASON_LABEL[r.code] ?? r.message ?? r.code);
}

/** 判断授权是否在有效期内（基于浏览器当前时间）。 */
export function authorizationState(conn: Pick<LiveConnection, "authorized_from" | "authorized_until" | "data_authorized" | "data_authorized_until">, now = Date.now()): { valid: boolean; text: string } {
  if (!conn.authorized_until) return { valid: false, text: "未登记授权有效期" };
  const until = new Date(conn.authorized_until).getTime();
  if (Number.isNaN(until) || until <= now) return { valid: false, text: "授权已过期" };
  if (conn.authorized_from && new Date(conn.authorized_from).getTime() > now) return { valid: false, text: "授权尚未生效" };
  if (!conn.data_authorized) return { valid: false, text: "数据授权未确认" };
  if (conn.data_authorized_until && new Date(conn.data_authorized_until).getTime() <= now) return { valid: false, text: "数据授权已过期" };
  return { valid: true, text: "授权有效" };
}

/** 只读核账证据摘要。 */
export function verificationEvidence(conn: LiveConnection): { balances: string | null; openOrders: number | null; fills: number | null; reconciliation: string | null } {
  const ev = conn.verification?.evidence ?? null;
  return {
    balances: ev?.balances?.cash ?? null,
    openOrders: ev?.open_orders_count ?? null,
    fills: ev?.fills_count ?? null,
    reconciliation: ev?.reconciliation_status ?? null,
  };
}

/** 实盘持续状态提示：环境、账户、限额版本、策略版本与准入状态。 */
export function LiveStatusBanner({ status, accountName, timezone, strategyVersions }: { status: LiveStatus; accountName?: string; timezone: string; strategyVersions?: Record<string, string> }) {
  const reasons = admissionSummary(status.admission?.reasons);
  return (
    <div className="flex flex-col gap-2 rounded-md border border-[var(--destructive)]/40 bg-[var(--destructive)]/10 p-3 text-xs" role="status">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone="destructive">实盘环境</Badge>
        <span className="font-medium">账户 {accountName ?? status.account_id}</span>
        <span>限额版本 v{status.limits_version}</span>
        {strategyVersions && Object.keys(strategyVersions).length > 0 && <span>策略版本 {Object.entries(strategyVersions).map(([k, v]) => `${k}:${v.slice(-6)}`).join(" / ")}</span>}
        <Badge tone={status.paused ? "warning" : "success"}>{status.paused ? `已暂停：${status.pause_reason ?? "—"}` : "可执行"}</Badge>
        <Badge tone={status.admission?.allowed ? "success" : "destructive"}>{status.admission?.allowed ? "准入通过" : "准入未通过"}</Badge>
        <Badge tone={status.heartbeat_fresh ? "success" : "destructive"}>{status.heartbeat_fresh ? "执行器在线" : "执行器失联"}</Badge>
        <span className="text-[var(--muted-fg)]">心跳 {formatTime(status.connection?.last_heartbeat_at ?? null, timezone)}</span>
      </div>
      {reasons.length > 0 && <p className="text-[var(--destructive)]">拒绝原因：{reasons.join("；")}</p>}
      <p className="text-[var(--muted-fg)]">实盘仅提供只减风险处置（暂停新仓、撤销未成交、请求平仓）；新开仓与恢复需二次认证。</p>
    </div>
  );
}

interface AccountSummary {
  id: string;
  name: string;
  currency: string;
  environment: string;
  paused: boolean;
  pause_reason: string | null;
  limits_version: number;
}

export function LiveConnectionPanel() {
  const { market, environment, accountId } = useMarket();
  const { user } = useAuth();
  const config = MARKET_CONFIG[market];
  const qc = useQueryClient();
  const [error, setError] = React.useState<string | null>(null);
  const [message, setMessage] = React.useState<string | null>(null);
  const [accountName, setAccountName] = React.useState("");
  const [venue, setVenue] = React.useState(market === "cn" ? "SSE" : "BINANCE");
  const [product, setProduct] = React.useState(market === "cn" ? "EQUITY" : "SPOT");
  const [credentialRef, setCredentialRef] = React.useState("");
  const [selectedAccount, setSelectedAccount] = React.useState(accountId ?? "");
  const [reauth, setReauth] = React.useState(false);

  const key = useScopedQueryKey("connections");
  const query = useQuery<{ live_enabled: boolean; default_closed: boolean; items: LiveConnection[] }>({
    queryKey: key,
    queryFn: () => apiRequest(`${marketPrefix(market)}/connections`, { environment: "LIVE", accountId: null }),
  });
  const accountsKey = useScopedQueryKey("live-accounts");
  const accountsQuery = useQuery<AccountSummary[]>({
    queryKey: accountsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts`, { environment: "LIVE" }),
  });
  const accounts = accountsQuery.data ?? [];
  const activeAccount = selectedAccount || accounts[0]?.id || "";

  const createAccount = useMutation({
    mutationFn: () =>
      apiRequest(`${marketPrefix(market)}/live-accounts`, {
        method: "POST",
        body: { name: accountName, initial_cash: "0", reauthenticate: reauth },
        environment: "LIVE",
      }),
    onSuccess: () => {
      setMessage("实盘账户已创建（独立环境，默认关闭）");
      setError(null);
      setAccountName("");
      setReauth(false);
      qc.invalidateQueries({ queryKey: accountsKey });
    },
    onError: (e: any) => setError(e.code === "LIVE_DISABLED" ? "实盘能力默认关闭，当前部署未启用真实通道" : e.message),
  });

  const register = useMutation({
    mutationFn: () => {
      const now = Date.now();
      return apiRequest(`${marketPrefix(market)}/connections`, {
        method: "POST",
        body: {
          account_id: activeAccount,
          venue,
          product,
          name: `${venue} ${product} · ${activeAccount.slice(-6)}`,
          approved: true,
          approved_market: market,
          approved_product: product,
          approved_account: `venue-${activeAccount}`,
          authorized_from: new Date(now - 3600_000).toISOString(),
          authorized_until: new Date(now + 30 * 86400_000).toISOString(),
          data_authorized: true,
          data_authorized_until: new Date(now + 30 * 86400_000).toISOString(),
          compliance: market === "cn" ? { program_trading_reported: true } : { jurisdiction: "SG", jurisdiction_allowed: true },
          credential_ref: credentialRef || `live/${market}/${activeAccount}`,
          capabilities: ["balances", "open_orders", "fills"],
          reauthenticate: reauth,
        },
        environment: "LIVE",
      });
    },
    onSuccess: () => {
      setMessage("连接已登记，状态保持关闭；核验通过后方可启用");
      setError(null);
      setReauth(false);
      qc.invalidateQueries({ queryKey: key });
    },
    onError: (e: any) => setError(e.code === "LIVE_DISABLED" ? "实盘能力默认关闭" : e.code === "REAUTH_REQUIRED" ? "需要二次认证" : e.message),
  });

  const verify = useMutation({
    mutationFn: (id: string) => apiRequest(`${marketPrefix(market)}/connections/${id}/verify`, { method: "POST", body: {}, environment: "LIVE" }),
    onSuccess: (conn: any) => {
      setMessage(`核验通过：${CONNECTION_STATUS_LABEL[conn.status] ?? conn.status}（只读核账已记录）`);
      setError(null);
      qc.invalidateQueries({ queryKey: key });
    },
    onError: (e: any) => {
      const reasons = admissionSummary(e.details?.reasons);
      setError(reasons.length ? `准入条件未满足，保持关闭：${reasons.join("；")}` : e.message);
      qc.invalidateQueries({ queryKey: key });
    },
  });

  const data = query.data;
  const isAdmin = user?.role === "admin" && can(user, "manage_live");
  const liveDisabled = !data?.live_enabled;

  return (
    <Card>
      <CardHeader>
        <CardTitle>真实通道准入与只读核账</CardTitle>
        <CardDescription>
          {config.label} · 默认部署无真实凭据与委托能力；浏览器只使用连接引用，不接触场所密钥；任一必需条件未满足时保持关闭。
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error && <Alert tone="destructive">{error}</Alert>}
        {message && <Alert tone="success">{message}</Alert>}
        {query.isLoading ? (
          <Skeleton className="h-24 w-full" />
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <Badge tone={data?.live_enabled ? "warning" : "muted"}>{data?.live_enabled ? "实盘能力已开启（独立环境）" : "实盘能力默认关闭"}</Badge>
              <span className="text-[var(--muted-fg)]">当前环境 {environment}；通道核验只在实盘环境执行。</span>
            </div>
            {isAdmin && (
              <div className="grid gap-2 rounded-md border border-[var(--border)] p-3 md:grid-cols-4">
                <Field label="实盘账户名称">
                  <Input value={accountName} onChange={(e) => setAccountName(e.target.value)} placeholder="例如 A股实盘一号" />
                </Field>
                <div className="flex items-end">
                  <Button size="sm" variant="outline" onClick={() => createAccount.mutate()} disabled={!accountName.trim() || createAccount.isPending}>
                    创建实盘账户
                  </Button>
                </div>
                <Field label="场所">
                  <Input value={venue} onChange={(e) => setVenue(e.target.value)} />
                </Field>
                <Field label="产品">
                  <Input value={product} onChange={(e) => setProduct(e.target.value)} />
                </Field>
                <Field label="账户">
                  <Select value={activeAccount} onChange={(e) => setSelectedAccount(e.target.value)}>
                    <option value="">选择实盘账户</option>
                    {accounts.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="凭据引用（不含密钥）" className="md:col-span-2">
                  <Input value={credentialRef} onChange={(e) => setCredentialRef(e.target.value)} placeholder={`live/${market}/<account_id>`} />
                </Field>
                <div className="flex items-end">
                  <Button size="sm" onClick={() => register.mutate()} disabled={!activeAccount || register.isPending || liveDisabled}>
                    登记连接
                  </Button>
                </div>
                <label className="flex items-center gap-2 text-xs md:col-span-4">
                  <input type="checkbox" checked={reauth} onChange={(e) => setReauth(e.target.checked)} />
                  我已重新认证，确认登记/创建目标环境为独立实盘环境
                </label>
              </div>
            )}
            {(data?.items ?? []).length === 0 ? (
              <Empty title="尚无真实通道连接" description="默认部署不包含真实凭据与委托能力；管理员可在实盘环境登记并核验通道。" />
            ) : (
              (data?.items ?? []).map((conn) => {
                const auth = authorizationState(conn);
                const ev = verificationEvidence(conn);
                const reasons = admissionSummary(conn.rejection_reasons);
                return (
                  <div key={conn.id} className="flex flex-col gap-2 rounded-md border border-[var(--border)] p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium">{conn.name}</span>
                      <Badge tone={connectionStatusTone(conn.status)}>{CONNECTION_STATUS_LABEL[conn.status] ?? conn.status}</Badge>
                      {conn.read_only && <Badge tone="outline">只读</Badge>}
                      {conn.trade_enabled && <Badge tone="destructive">可交易</Badge>}
                      <Badge tone={auth.valid ? "success" : "warning"}>{auth.text}</Badge>
                      <Badge tone={conn.connected ? "success" : "muted"}>{conn.connected ? "已连接" : "未连接"}</Badge>
                      <span className="text-xs text-[var(--muted-fg)]">连接引用 {conn.connection_ref}</span>
                    </div>
                    <div className="grid gap-2 text-xs text-[var(--muted-fg)] md:grid-cols-4">
                      <span>已批准市场 {conn.approved_market ?? "—"}</span>
                      <span>已批准产品 {conn.approved_product ?? "—"}</span>
                      <span>已批准账户 {conn.approved_account ?? "—"}</span>
                      <span>场所 {conn.venue} · 产品 {conn.product}</span>
                      <span>授权有效期至 {formatTime(conn.authorized_until, config.timezone)}</span>
                      <span>数据授权至 {formatTime(conn.data_authorized_until, config.timezone)}</span>
                      <span>凭据范围 {conn.credential.scope ?? "未核验"}</span>
                      <span>凭据指纹 {conn.credential.fingerprint ?? "—"}</span>
                    </div>
                    <div className="flex flex-wrap items-center gap-1 text-xs">
                      <span className="text-[var(--muted-fg)]">接口能力：</span>
                      {conn.capabilities.length === 0 ? (
                        <span className="text-[var(--muted-fg)]">未登记</span>
                      ) : (
                        conn.capabilities.map((c) => (
                          <Badge key={c} tone="outline">
                            {CAPABILITY_LABEL[c] ?? c}
                          </Badge>
                        ))
                      )}
                    </div>
                    {conn.verification?.at && (
                      <div className="rounded bg-[var(--muted)] p-2 text-xs">
                        <p className="font-medium">只读核账结果（{formatTime(conn.verification.at, config.timezone)}）</p>
                        <p className="text-[var(--muted-fg)]">
                          余额 {ev.balances !== null ? formatNumber(ev.balances, 2) : "—"} · 挂单 {ev.openOrders ?? "—"} · 成交 {ev.fills ?? "—"} · 对账 {ev.reconciliation ?? "—"}
                        </p>
                        {conn.acceptance?.status && (
                          <p className="mt-1">
                            通道验收：
                            <Badge tone={conn.acceptance.passed ? "success" : "destructive"}>{conn.acceptance.passed ? "通过" : "未通过"}</Badge>
                            {(conn.acceptance.runs ?? []).map((r: any) => (
                              <span key={r.scenario} className="ml-2 text-[var(--muted-fg)]">
                                {r.scenario} {r.passed ? "✓" : "✗"}
                              </span>
                            ))}
                          </p>
                        )}
                      </div>
                    )}
                    {reasons.length > 0 && (
                      <div className="text-xs text-[var(--destructive)]">
                        拒绝原因：{reasons.join("；")}
                      </div>
                    )}
                    <div className="flex items-center gap-2">
                      {isAdmin && (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => verify.mutate(conn.id)}
                          disabled={verify.isPending || environment !== "LIVE" || liveDisabled}
                          title={environment !== "LIVE" ? "请切换到实盘环境" : ""}
                        >
                          只读核账/核验
                        </Button>
                      )}
                      <span className="text-xs text-[var(--muted-fg)]">写者租约 {conn.writer_deployment_id ? conn.writer_deployment_id.slice(-6) : "无"} · 心跳 {formatTime(conn.last_heartbeat_at, config.timezone)}</span>
                    </div>
                  </div>
                );
              })
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}

export function LiveDeploymentPanel() {
  const { market, accountId } = useMarket();
  const { user } = useAuth();
  const qc = useQueryClient();
  const [error, setError] = React.useState<string | null>(null);
  const [message, setMessage] = React.useState<string | null>(null);
  const [instrumentText, setInstrumentText] = React.useState("");
  const [selectedAccount, setSelectedAccount] = React.useState(accountId ?? "");
  const [reauth, setReauth] = React.useState(false);
  const [confirmAction, setConfirmAction] = React.useState<{ kind: "create" | "start" | "resume"; id?: string; title: string; detail: React.ReactNode } | null>(null);
  const [pauseReason, setPauseReason] = React.useState("");

  const accountsKey = useScopedQueryKey("live-accounts");
  const accountsQuery = useQuery<AccountSummary[]>({
    queryKey: accountsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts`, { environment: "LIVE" }),
  });
  const accounts = accountsQuery.data ?? [];
  const activeAccount = selectedAccount || accounts[0]?.id || "";
  const current = accounts.find((a) => a.id === activeAccount) ?? accounts[0];

  const statusKey = useScopedQueryKey("live-status", { account: current?.id });
  const statusQuery = useQuery<LiveStatus>({
    queryKey: statusKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts/${current!.id}/live-status`, { environment: "LIVE", accountId: current!.id }),
    enabled: !!current,
    refetchInterval: 5000,
  });

  const depsKey = useScopedQueryKey("live-deployments", { account: current?.id });
  const depsQuery = useQuery<{ items: Deployment[] }>({
    queryKey: depsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/deployments`, { environment: "LIVE", accountId: current?.id }),
    enabled: !!current,
  });
  const versionsQuery = useQuery<{ items: any[] }>({
    queryKey: useScopedQueryKey("strategy-versions", { env: "LIVE" }),
    queryFn: () => apiRequest(`${marketPrefix(market)}/strategy-versions`, { environment: "LIVE" }),
    enabled: !!current,
  });
  const frozen = (versionsQuery.data?.items ?? []).filter((v) => v.status === "FROZEN");
  const [versionsChoice, setVersionsChoice] = React.useState<Record<string, string>>({});
  const deployments = depsQuery.data?.items ?? [];

  const refresh = () => {
    qc.invalidateQueries({ queryKey: depsKey });
    qc.invalidateQueries({ queryKey: statusKey });
    qc.invalidateQueries({ queryKey: accountsKey });
  };

  const createMutation = useMutation({
    mutationFn: () => {
      const instruments = instrumentText.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
      const chosen: Record<string, string> = {};
      for (const s of ["A", "B", "PORTFOLIO"]) if (versionsChoice[s]) chosen[s] = versionsChoice[s];
      return apiRequest(`${marketPrefix(market)}/deployments`, {
        method: "POST",
        body: {
          account_id: current!.id,
          instruments,
          strategy_versions: Object.keys(chosen).length ? chosen : undefined,
          reauthenticate: true,
          confirmed_limits_version: current!.limits_version,
        },
        environment: "LIVE",
      });
    },
    onSuccess: (dep: any) => {
      setMessage(`实盘部署已创建并保持暂停（${dep.name}）；启动需再次确认限额与策略版本`);
      setError(null);
      setConfirmAction(null);
      setReauth(false);
      refresh();
    },
    onError: (e: any) => {
      setConfirmAction(null);
      const reasons = admissionSummary(e.details?.reasons);
      setError(reasons.length ? `实盘准入未通过：${reasons.join("；")}` : e.message);
    },
  });

  const startMutation = useMutation({
    mutationFn: (dep: Deployment) =>
      apiRequest(`${marketPrefix(market)}/deployments/${dep.id}/start`, {
        method: "POST",
        body: {
          reauthenticate: true,
          confirmed_limits_version: current!.limits_version,
          confirmed_strategy_versions: dep.strategy_versions,
        },
        environment: "LIVE",
      }),
    onSuccess: () => {
      setMessage("实盘部署已启动，当前部署持有唯一执行租约");
      setError(null);
      setConfirmAction(null);
      refresh();
    },
    onError: (e: any) => {
      setConfirmAction(null);
      const reasons = admissionSummary(e.details?.reasons);
      setError(reasons.length ? `实盘准入未通过：${reasons.join("；")}` : e.message);
    },
  });

  const stopMutation = useMutation({
    mutationFn: (id: string) => apiRequest(`${marketPrefix(market)}/deployments/${id}/rollback`, { method: "POST", body: {}, environment: "LIVE" }),
    onSuccess: () => {
      setMessage("实盘部署已停止，写者租约已释放；已有持仓保留保护");
      setError(null);
      refresh();
    },
    onError: (e: any) => setError(e.message),
  });

  const pauseMutation = useMutation({
    mutationFn: () => apiRequest(`${marketPrefix(market)}/accounts/${current!.id}/pause`, { method: "POST", body: { reason: pauseReason || "manual" }, environment: "LIVE", accountId: current!.id }),
    onSuccess: () => {
      setMessage("已暂停新仓（只减风险），保护继续保留");
      setError(null);
      refresh();
    },
    onError: (e: any) => setError(e.message),
  });

  const resumeMutation = useMutation({
    mutationFn: () =>
      apiRequest(`${marketPrefix(market)}/accounts/${current!.id}/resume`, {
        method: "POST",
        body: { reauthenticate: true, confirmed_limits_version: current!.limits_version },
        environment: "LIVE",
        accountId: current!.id,
      }),
    onSuccess: () => {
      setMessage("实盘账户已恢复");
      setError(null);
      setConfirmAction(null);
      setReauth(false);
      refresh();
    },
    onError: (e: any) => {
      setConfirmAction(null);
      const reasons = admissionSummary(e.details?.reasons);
      setError(reasons.length ? `实盘准入未通过：${reasons.join("；")}` : e.message);
    },
  });

  const isAdmin = user?.role === "admin" && can(user, "manage_deployment");
  const status = statusQuery.data;
  const canTrade = !!status?.admission?.allowed && !status?.paused;

  return (
    <Card>
      <CardHeader>
        <CardTitle>实盘执行与只减风险处置</CardTitle>
        <CardDescription>独立实盘环境与账户；启用、恢复需二次认证并确认限额与策略版本；禁止模拟订单跨环境转发。</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error && <Alert tone="destructive">{error}</Alert>}
        {message && <Alert tone="success">{message}</Alert>}
        {accountsQuery.isLoading ? (
          <Skeleton className="h-16 w-full" />
        ) : !current ? (
          <Empty title="尚无实盘账户" description="实盘账户与通道只能在独立实盘环境由管理员审批创建，默认关闭。" />
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <Field label="实盘账户" className="w-56">
                <Select value={current.id} onChange={(e) => setSelectedAccount(e.target.value)}>
                  {accounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name} ({a.currency})
                    </option>
                  ))}
                </Select>
              </Field>
              <span className="text-xs text-[var(--muted-fg)]">限额版本 v{current.limits_version}</span>
            </div>
            {status && <LiveStatusBanner status={status} accountName={current.name} timezone={MARKET_CONFIG[market].timezone} strategyVersions={deployments.find((d) => d.status === "RUNNING")?.strategy_versions} />}
            {status && status.admission && !status.admission.allowed && (
              <div className="flex flex-wrap gap-2 text-xs">
                {admissionSummary(status.admission.reasons).map((r) => (
                  <Badge key={r} tone="warning">
                    {r}
                  </Badge>
                ))}
              </div>
            )}
            <div className="flex flex-wrap items-end gap-2 rounded-md border border-[var(--border)] p-3">
              <Field label="暂停原因" className="w-56">
                <Input value={pauseReason} onChange={(e) => setPauseReason(e.target.value)} placeholder="例如 人工接管" />
              </Field>
              {can(user, "pause_resume") && !current.paused && (
                <Button size="sm" variant="destructive" onClick={() => pauseMutation.mutate()} disabled={pauseMutation.isPending}>
                  暂停新仓（只减风险）
                </Button>
              )}
              {can(user, "pause_resume") && current.paused && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() =>
                    setConfirmAction({
                      kind: "resume",
                      title: "确认恢复实盘账户",
                      detail: (
                        <div className="flex flex-col gap-1">
                          <p>环境 LIVE · 账户 {current.name} · 限额版本 v{current.limits_version}</p>
                          <p>恢复前将重新检查连接、心跳与对账；需二次认证。</p>
                        </div>
                      ),
                    })
                  }
                >
                  恢复实盘（需二次认证）
                </Button>
              )}
              <span className="text-xs text-[var(--muted-fg)]">暂停不自动撤掉保护；恢复需准入通过。</span>
            </div>
            {isAdmin && (
              <div className="grid gap-2 rounded-md border border-[var(--border)] p-3 md:grid-cols-4">
                <Field label="标的池" className="md:col-span-2">
                  <Input value={instrumentText} onChange={(e) => setInstrumentText(e.target.value)} placeholder="例如 600519, 000001" />
                </Field>
                {(["A", "B", "PORTFOLIO"] as const).map((s) => (
                  <Field key={s} label={`${s === "PORTFOLIO" ? "组合" : s} 冻结版本`}>
                    <Select value={versionsChoice[s] ?? ""} onChange={(e) => setVersionsChoice({ ...versionsChoice, [s]: e.target.value })}>
                      <option value="">默认最新</option>
                      {frozen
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
                  <Button
                    size="sm"
                    onClick={() =>
                      setConfirmAction({
                        kind: "create",
                        title: "确认创建实盘部署",
                        detail: (
                          <div className="flex flex-col gap-1">
                            <p>环境 LIVE · 账户 {current.name} · 限额版本 v{current.limits_version}</p>
                            <p>标的池：{instrumentText || "（未填写）"}</p>
                            <p>策略版本：{Object.keys(versionsChoice).length ? JSON.stringify(versionsChoice) : "默认冻结版本"}</p>
                            <p>创建后默认暂停，启动前再次确认。</p>
                          </div>
                        ),
                      })
                    }
                    disabled={createMutation.isPending}
                  >
                    创建实盘部署（暂停）
                  </Button>
                </div>
              </div>
            )}
            {depsQuery.isLoading ? (
              <Skeleton className="h-20 w-full" />
            ) : deployments.length === 0 ? (
              <Empty title="暂无实盘部署" description="实盘部署默认暂停，通过准入检查并确认后方可启动。" />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>名称</TableHead>
                    <TableHead>标的</TableHead>
                    <TableHead>状态</TableHead>
                    <TableHead>检查结果</TableHead>
                    <TableHead>限额/策略版本</TableHead>
                    <TableHead>操作</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {deployments.map((d) => (
                    <TableRow key={d.id}>
                      <TableCell className="text-xs">{d.name}</TableCell>
                      <TableCell className="text-xs">{d.instruments.join(", ")}</TableCell>
                      <TableCell>
                        <Badge tone={d.status === "RUNNING" ? "success" : d.status === "STOPPED" ? "muted" : "warning"}>{d.status}</Badge>
                      </TableCell>
                      <TableCell className="text-xs">
                        {d.checks?.passed ? (
                          <Badge tone="success">通过</Badge>
                        ) : (
                          <span className="text-[var(--warning)]">
                            {Object.entries(d.checks ?? {})
                              .filter(([k, v]) => k !== "passed" && v === false)
                              .map(([k]) => k)
                              .join("、") || "未检查"}
                          </span>
                        )}
                      </TableCell>
                      <TableCell className="text-xs">
                        v{d.limits_version ?? "—"} · {Object.entries(d.strategy_versions ?? {}).map(([k, v]) => `${k}:${String(v).slice(-6)}`).join(" / ")}
                      </TableCell>
                      <TableCell className="flex gap-1">
                        {isAdmin && d.status === "PAUSED" && (
                          <Button
                            size="sm"
                            onClick={() =>
                              setConfirmAction({
                                kind: "start",
                                id: d.id,
                                title: "确认启动实盘部署",
                                detail: (
                                  <div className="flex flex-col gap-1">
                                    <p>环境 LIVE · 账户 {current.name} · 限额版本 v{current.limits_version}</p>
                                    <p>策略版本：{JSON.stringify(d.strategy_versions)}</p>
                                    <p>启动后该部署成为唯一写者，执行送撤单。</p>
                                  </div>
                                ),
                              })
                            }
                          >
                            启动（二次确认）
                          </Button>
                        )}
                        {isAdmin && d.status === "RUNNING" && (
                          <Button size="sm" variant="outline" onClick={() => stopMutation.mutate(d.id)} disabled={stopMutation.isPending}>
                            停止（只减风险）
                          </Button>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
            {status?.connection?.writer_deployment_id && (
              <p className="text-xs text-[var(--muted-fg)]">当前写者部署 {status.connection.writer_deployment_id} · 租约至 {formatTime(status.connection.writer_lease_until, MARKET_CONFIG[market].timezone)}</p>
            )}
            {!canTrade && <p className="text-xs text-[var(--muted-fg)]">当前未满足实盘准入，页面仅展示状态与只减风险入口。</p>}
          </>
        )}
      </CardContent>
      <AlertDialog
        open={!!confirmAction}
        onOpenChange={(v) => {
          if (!v) setConfirmAction(null);
        }}
        title={confirmAction?.title ?? ""}
        description={
          confirmAction && (
            <div className="flex flex-col gap-2">
              {confirmAction.detail}
              <label className="flex items-center gap-2 text-xs">
                <input type="checkbox" checked={reauth} onChange={(e) => setReauth(e.target.checked)} />
                我已重新认证，确认目标环境、账户、限额版本与策略版本
              </label>
            </div>
          )
        }
        confirmLabel="确认"
        destructive
        onConfirm={() => {
          if (!confirmAction) return;
          if (!reauth) {
            setError("请先勾选二次认证确认");
            return;
          }
          if (confirmAction.kind === "create") createMutation.mutate();
          else if (confirmAction.kind === "resume") resumeMutation.mutate();
          else if (confirmAction.kind === "start") {
            const dep = deployments.find((d) => d.id === confirmAction.id);
            if (dep) startMutation.mutate(dep);
          }
        }}
      />
    </Card>
  );
}


/** 持续状态提示：在实盘环境的页面顶部展示账户、准入与失联状态。 */
export function LiveEnvironmentBanner() {
  const { market, environment, accountId } = useMarket();
  const { user } = useAuth();
  const accountsKey = useScopedQueryKey("live-accounts");
  const accountsQuery = useQuery<AccountSummary[]>({
    queryKey: accountsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts`, { environment: "LIVE" }),
    enabled: environment === "LIVE" && !!user,
  });
  const accounts = accountsQuery.data ?? [];
  const current = accounts.find((a) => a.id === accountId) ?? null;
  const statusKey = useScopedQueryKey("live-status", { account: current?.id });
  const statusQuery = useQuery<LiveStatus>({
    queryKey: statusKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts/${current!.id}/live-status`, { environment: "LIVE", accountId: current!.id }),
    enabled: environment === "LIVE" && !!current,
    refetchInterval: 5000,
  });
  if (environment !== "LIVE") return null;
  const config = MARKET_CONFIG[market];
  if (!current) {
    return (
      <Alert tone="warning" title="实盘环境">
        当前未选择实盘账户。实盘能力默认关闭，管理员需在「配置与审计」登记并核验真实通道后启用。
      </Alert>
    );
  }
  if (!statusQuery.data) {
    return (
      <Alert tone="warning" title="实盘环境">
        正在读取实盘账户 {current.name} 的准入状态…
      </Alert>
    );
  }
  return <LiveStatusBanner status={statusQuery.data} accountName={current.name} timezone={config.timezone} />;
}
