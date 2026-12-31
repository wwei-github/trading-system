/** 风控与告警：风险告警与通知中心、操作审计与运行保障（F31/F32）。 */
import * as React from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest, marketPrefix } from "@/api/client";
import { useAuth, can } from "@/app/auth";
import { useMarket } from "@/app/market-context";
import { useScopedQueryKey } from "@/data/queries";
import { useMarketEvents } from "@/data/events";
import { MARKET_CONFIG, formatTime } from "@/markets/config";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, Empty, Field, Input, Select, Skeleton, Tabs } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

export interface AlertItem {
  id: string;
  market: string;
  account_id: string | null;
  alert_key: string;
  alert_type: string;
  severity: string;
  resource_type: string;
  resource_id: string;
  message: string;
  count: number;
  status: string;
  first_seen_at: string;
  last_seen_at: string;
  acked_by: string | null;
  acked_at: string | null;
  resolved_at: string | null;
  timeline: { at: string; event: string; by?: string; evidence?: string; count?: number }[];
}

export const ALERT_STATUS_LABEL: Record<string, string> = {
  ACTIVE: "未确认",
  ACKED: "已确认",
  RESOLVED: "已解除",
};

export const ALERT_SEVERITY_TONE: Record<string, "destructive" | "warning" | "muted" | "default"> = {
  CRITICAL: "destructive",
  WARNING: "warning",
  INFO: "muted",
};

export const ALERT_TYPE_LABEL: Record<string, string> = {
  FEED_DISCONNECTED: "行情断流",
  FEED_GAP: "行情缺口",
  EXIT_BLOCKED: "受阻退出",
  RECONCILIATION_DIFF: "对账差异",
};

/** 告警对象跳转地址：按市场与对象类型定位到对应页面。 */
export function alertTarget(alert: AlertItem, market: string): string {
  if (alert.resource_type === "feed") return `/${market}/overview`;
  if (alert.resource_type === "position") return `/${market}/positions`;
  if (alert.resource_type === "reconciliation") return `/${market}/risk?tab=reconcile`;
  return `/${market}/risk`;
}

/** 持续时间（秒），用于展示告警持续时间。 */
export function alertDuration(alert: AlertItem, now: number = Date.now()): string {
  const start = new Date(alert.first_seen_at).getTime();
  const end = alert.resolved_at ? new Date(alert.resolved_at).getTime() : now;
  if (Number.isNaN(start) || Number.isNaN(end)) return "—";
  const seconds = Math.max(0, Math.floor((end - start) / 1000));
  if (seconds < 60) return `${seconds} 秒`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时`;
  return `${Math.floor(seconds / 86400)} 天`;
}

export function AlertsPanel() {
  const { market, environment, accountId } = useMarket();
  const { user } = useAuth();
  const config = MARKET_CONFIG[market];
  const qc = useQueryClient();
  const [error, setError] = React.useState<string | null>(null);
  const [statusFilter, setStatusFilter] = React.useState("");
  const [expanded, setExpanded] = React.useState<string | null>(null);
  const key = useScopedQueryKey("alerts", { status: statusFilter });
  const query = useQuery<{ items: AlertItem[]; unread: number }>({
    queryKey: key,
    queryFn: () => apiRequest(`${marketPrefix(market)}/alerts${statusFilter ? `?status=${statusFilter}` : ""}`, { environment, accountId }),
  });
  useMarketEvents({
    enabled: true,
    market,
    environment,
    accountId,
    generation: 0,
    onEvent: (ev) => {
      if (["risk.alert", "alert.changed"].includes(ev.type)) {
        qc.invalidateQueries({ queryKey: useScopedQueryKey("alerts", { status: statusFilter }) });
        qc.invalidateQueries({ queryKey: useScopedQueryKey("overview") });
      }
    },
  });
  const ackMutation = useMutation({
    mutationFn: (id: string) => apiRequest(`${marketPrefix(market)}/alerts/${id}/ack`, { method: "POST", body: {}, environment, accountId }),
    onSuccess: () => {
      setError(null);
      qc.invalidateQueries({ queryKey: useScopedQueryKey("alerts", { status: statusFilter }) });
      qc.invalidateQueries({ queryKey: useScopedQueryKey("overview") });
    },
    onError: (e: any) => setError(e.message),
  });
  const items = query.data?.items ?? [];
  const unread = query.data?.unread ?? 0;

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          风险告警与通知中心 <Badge tone={unread > 0 ? "destructive" : "muted"}>未读 {unread}</Badge>
        </CardTitle>
        <CardDescription>
          {config.label} 市场内未读数；重复故障合并为一条活跃告警并更新次数；确认已读不解除风险，恢复证据到达才关闭。
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error && <Alert tone="destructive">{error}</Alert>}
        <div className="flex items-center gap-2">
          <Select aria-label="告警状态" className="w-40" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option value="">全部状态</option>
            <option value="ACTIVE">未确认</option>
            <option value="ACKED">已确认</option>
            <option value="RESOLVED">已解除</option>
          </Select>
        </div>
        {query.isLoading ? (
          <Skeleton className="h-24 w-full" />
        ) : query.isError ? (
          <Alert tone="destructive">告警加载失败</Alert>
        ) : items.length === 0 ? (
          <Empty title="暂无告警" description="当前市场没有匹配的告警。" />
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>级别</TableHead>
                <TableHead>异常</TableHead>
                <TableHead>对象</TableHead>
                <TableHead>次数</TableHead>
                <TableHead>持续时间</TableHead>
                <TableHead>最近发生</TableHead>
                <TableHead>状态</TableHead>
                <TableHead>操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((a) => (
                <React.Fragment key={a.id}>
                  <TableRow className="cursor-pointer" onClick={() => setExpanded(expanded === a.id ? null : a.id)}>
                    <TableCell>
                      <Badge tone={ALERT_SEVERITY_TONE[a.severity] ?? "default"}>{a.severity}</Badge>
                    </TableCell>
                    <TableCell className="text-xs">
                      <p className="font-medium">{ALERT_TYPE_LABEL[a.alert_type] ?? a.alert_type}</p>
                      <p className="text-[var(--muted-fg)]">{a.message}</p>
                    </TableCell>
                    <TableCell className="text-xs">
                      <Link className="underline" to={alertTarget(a, market)} onClick={(e) => e.stopPropagation()}>
                        {a.resource_type}:{a.resource_id}
                      </Link>
                    </TableCell>
                    <TableCell className="num text-xs">{a.count}</TableCell>
                    <TableCell className="text-xs">{alertDuration(a)}</TableCell>
                    <TableCell className="text-xs">{formatTime(a.last_seen_at, config.timezone)}</TableCell>
                    <TableCell>
                      <Badge tone={a.status === "ACTIVE" ? "destructive" : a.status === "ACKED" ? "warning" : "success"}>
                        {ALERT_STATUS_LABEL[a.status] ?? a.status}
                      </Badge>
                    </TableCell>
                    <TableCell>
                      {can(user, "ack_alert") && a.status === "ACTIVE" && (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={(e) => {
                            e.stopPropagation();
                            ackMutation.mutate(a.id);
                          }}
                          disabled={ackMutation.isPending}
                        >
                          确认已读
                        </Button>
                      )}
                    </TableCell>
                  </TableRow>
                  {expanded === a.id && (
                    <TableRow>
                      <TableCell colSpan={8} className="bg-[var(--muted)]/40 text-xs">
                        <p className="mb-1 font-medium">处置时间线</p>
                        <ol className="flex flex-col gap-1">
                          {a.timeline.map((t, i) => (
                            <li key={i}>
                              {formatTime(t.at, config.timezone)} · {t.event}
                              {t.by ? ` · ${t.by}` : ""}
                              {t.evidence ? ` · 证据：${t.evidence}` : ""}
                              {t.count ? ` · 第 ${t.count} 次` : ""}
                            </li>
                          ))}
                        </ol>
                      </TableCell>
                    </TableRow>
                  )}
                </React.Fragment>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}

interface AuditEvent {
  id: number;
  actor_name: string;
  action: string;
  market: string;
  resource_type: string;
  resource_id: string;
  request_id: string;
  reason: string;
  before: Record<string, any> | null;
  after: Record<string, any> | null;
  result: string;
  created_at: string;
}

interface OperationsStatus {
  market: string;
  jobs: { queued: number; running: number; total: number; oldest_queued_at: string | null };
  heartbeats: { service: string; last_heartbeat_at: string; backlog: number; detail: Record<string, any> }[];
  backup: { last_drill_at: string | null; note: string };
}

export function AuditPanel() {
  const { market, environment, accountId } = useMarket();
  const config = MARKET_CONFIG[market];
  const [actor, setActor] = React.useState("");
  const [action, setAction] = React.useState("");
  const [requestId, setRequestId] = React.useState("");
  const [since, setSince] = React.useState("");
  const [until, setUntil] = React.useState("");
  const filters = { actor, action, requestId, since, until };
  const auditKey = useScopedQueryKey("audit-events", filters);
  const query = useQuery<{ items: AuditEvent[] }>({
    queryKey: auditKey,
    queryFn: () => {
      const params = new URLSearchParams();
      if (actor) params.set("actor", actor);
      if (action) params.set("action", action);
      if (requestId) params.set("request_id", requestId);
      if (since) params.set("since", new Date(since).toISOString());
      if (until) params.set("until", new Date(until).toISOString());
      const qs = params.toString();
      return apiRequest(`${marketPrefix(market)}/audit-events${qs ? `?${qs}` : ""}`, { environment, accountId });
    },
  });
  const statusQuery = useQuery<OperationsStatus>({
    queryKey: useScopedQueryKey("operations-status"),
    queryFn: () => apiRequest(`${marketPrefix(market)}/operations/status`, { environment, accountId }),
  });
  const events = query.data?.items ?? [];
  const status = statusQuery.data;

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader>
          <CardTitle>操作审计</CardTitle>
          <CardDescription>按人、动作、时间和请求 ID 查询；差异字段已脱敏，不记录凭据。</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div className="grid gap-2 md:grid-cols-5">
            <Field label="操作人">
              <Input value={actor} onChange={(e) => setActor(e.target.value)} placeholder="用户名" />
            </Field>
            <Field label="动作">
              <Input value={action} onChange={(e) => setAction(e.target.value)} placeholder="例如 account.paused" />
            </Field>
            <Field label="请求 ID">
              <Input value={requestId} onChange={(e) => setRequestId(e.target.value)} />
            </Field>
            <Field label="开始时间">
              <Input type="datetime-local" value={since} onChange={(e) => setSince(e.target.value)} />
            </Field>
            <Field label="结束时间">
              <Input type="datetime-local" value={until} onChange={(e) => setUntil(e.target.value)} />
            </Field>
          </div>
          {query.isLoading ? (
            <Skeleton className="h-24 w-full" />
          ) : query.isError ? (
            <Alert tone="destructive">审计记录加载失败</Alert>
          ) : events.length === 0 ? (
            <Empty title="暂无匹配的审计记录" description="调整筛选条件后重试。" />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>时间</TableHead>
                  <TableHead>操作人</TableHead>
                  <TableHead>动作</TableHead>
                  <TableHead>对象</TableHead>
                  <TableHead>原因</TableHead>
                  <TableHead>请求 ID</TableHead>
                  <TableHead>差异（脱敏）</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {events.map((e) => (
                  <TableRow key={e.id}>
                    <TableCell className="text-xs">{formatTime(e.created_at, config.timezone)}</TableCell>
                    <TableCell className="text-xs">{e.actor_name}</TableCell>
                    <TableCell className="text-xs">{e.action}</TableCell>
                    <TableCell className="text-xs">
                      {e.resource_type}:{e.resource_id}
                    </TableCell>
                    <TableCell className="text-xs">{e.reason || "—"}</TableCell>
                    <TableCell className="text-xs">{e.request_id || "—"}</TableCell>
                    <TableCell className="max-w-72 text-xs">
                      {(e.before || e.after) && (
                        <details>
                          <summary className="cursor-pointer text-[var(--muted-fg)]">查看差异</summary>
                          <pre className="mt-1 max-h-40 overflow-auto rounded bg-[var(--muted)] p-2">
                            {JSON.stringify({ before: e.before, after: e.after }, null, 2)}
                          </pre>
                        </details>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>运行保障</CardTitle>
          <CardDescription>服务心跳、任务积压与恢复演练状态；恢复备份后先只读对账，不重放外部委托。</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          {statusQuery.isLoading ? (
            <Skeleton className="h-20 w-full" />
          ) : statusQuery.isError || !status ? (
            <Alert tone="destructive">运行状态加载失败</Alert>
          ) : (
            <>
              <div className="grid gap-3 md:grid-cols-4">
                <div>
                  <p className="text-xs text-[var(--muted-fg)]">排队任务</p>
                  <p className="num text-lg font-semibold">{status.jobs.queued}</p>
                </div>
                <div>
                  <p className="text-xs text-[var(--muted-fg)]">运行任务</p>
                  <p className="num text-lg font-semibold">{status.jobs.running}</p>
                </div>
                <div>
                  <p className="text-xs text-[var(--muted-fg)]">最早排队</p>
                  <p className="text-sm">{formatTime(status.jobs.oldest_queued_at, config.timezone)}</p>
                </div>
                <div>
                  <p className="text-xs text-[var(--muted-fg)]">最近恢复演练</p>
                  <p className="text-sm">{status.backup.last_drill_at ? formatTime(status.backup.last_drill_at, config.timezone) : "尚未演练"}</p>
                </div>
              </div>
              <p className="text-xs text-[var(--muted-fg)]">{status.backup.note}</p>
              {status.heartbeats.length === 0 ? (
                <Empty title="暂无服务心跳" description="worker 启动后会上报心跳与积压。" />
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>服务</TableHead>
                      <TableHead>最近心跳</TableHead>
                      <TableHead>积压</TableHead>
                      <TableHead>详情</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {status.heartbeats.map((h) => (
                      <TableRow key={h.service}>
                        <TableCell className="text-xs">{h.service}</TableCell>
                        <TableCell className="text-xs">{formatTime(h.last_heartbeat_at, config.timezone)}</TableCell>
                        <TableCell className="num text-xs">{h.backlog}</TableCell>
                        <TableCell className="max-w-64 truncate text-xs" title={JSON.stringify(h.detail)}>
                          {JSON.stringify(h.detail)}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

export function RiskPage() {
  const { market } = useMarket();
  const config = MARKET_CONFIG[market];
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = searchParams.get("tab") ?? "alerts";
  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-lg font-semibold">{config.label} · 风控与告警</h1>
        <p className="text-sm text-[var(--muted-fg)]">告警按市场隔离；切换市场后旧提示不会保留。</p>
      </div>
      <Tabs
        value={tab}
        onValueChange={(v) => {
          const next = new URLSearchParams(searchParams);
          next.set("tab", v);
          setSearchParams(next, { replace: true });
        }}
        items={[
          { value: "alerts", label: "告警中心" },
          { value: "audit", label: "审计与运行保障" },
        ]}
      />
      {tab === "alerts" ? <AlertsPanel /> : <AuditPanel />}
    </div>
  );
}
