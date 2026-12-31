/** 持仓与委托：持仓、保护、受阻退出、订单时间线、成交、账本与人工处置（F26/F27/F30）。 */
import * as React from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest, marketPrefix, newIdempotencyKey } from "@/api/client";
import { useAuth, can } from "@/app/auth";
import { useMarket } from "@/app/market-context";
import { useScopedQueryKey } from "@/data/queries";
import { useMarketEvents } from "@/data/events";
import { MARKET_CONFIG, formatNumber, formatTime } from "@/markets/config";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, AlertDialog, Empty, Field, Input, Select, Skeleton, Tabs, Textarea } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

interface AccountSummary {
  id: string;
  name: string;
  currency: string;
  paused: boolean;
  pause_reason: string | null;
}

interface Position {
  id: string;
  market: string;
  account_id: string;
  instrument_id: string;
  symbol: string;
  strategy: string;
  deployment_id: string | null;
  quantity: string;
  available_quantity: string;
  frozen_quantity: string;
  avg_cost: string;
  mark_price: string | null;
  unrealized_pnl: string | null;
  stop_price: string | null;
  target_price: string | null;
  protection_status: string;
  protection_source: string;
  protection_quantity: string;
  last_verified_at: string | null;
  status: string;
  exit_blocked: boolean;
  exit_block_reason: string | null;
  exit_blocked_since: string | null;
  version: number;
}

interface Order {
  id: string;
  account_id: string;
  deployment_id: string | null;
  decision_id: string | null;
  instrument_id: string;
  strategy: string;
  side: string;
  order_type: string;
  quantity: string;
  filled_quantity: string;
  price: string | null;
  stop_price: string | null;
  status: string;
  client_order_id: string;
  reason: string | null;
  version: number;
  detail: Record<string, any>;
  created_at: string;
  updated_at: string;
}

interface Fill {
  id: string;
  order_id: string;
  venue_fill_id: string;
  quantity: string;
  price: string;
  fee: string;
  fee_currency: string;
  occurred_at: string;
}

interface LedgerEntry {
  seq: number;
  entry_type: string;
  instrument_id: string | null;
  currency: string;
  quantity: string;
  amount: string;
  balance_after: string | null;
  detail: Record<string, any>;
  created_at: string;
}

export const ORDER_STATUS_LABEL: Record<string, string> = {
  SUBMITTING: "发送中",
  WORKING: "挂单中",
  PARTIAL: "部分成交",
  FILLED: "已成交",
  CANCELLED: "已撤单",
  REJECTED: "已拒绝",
  UNKNOWN: "状态未知",
  EXPIRED: "已过期",
};

export const ORDER_STATUS_TONE: Record<string, "success" | "warning" | "destructive" | "muted" | "default"> = {
  SUBMITTING: "default",
  WORKING: "default",
  PARTIAL: "warning",
  FILLED: "success",
  CANCELLED: "muted",
  REJECTED: "destructive",
  UNKNOWN: "destructive",
  EXPIRED: "muted",
};

export const PROTECTION_LABEL: Record<string, string> = {
  ACTIVE: "保护生效",
  PENDING: "待确认",
  LOCAL_ONLY: "仅本地",
  UNAVAILABLE: "未保护",
};

/** 订单时间线：计划 → 委托 → 成交 → 撤销。 */
export function orderTimeline(order: Order, fills: Fill[]): { at: string; label: string; detail: string }[] {
  const out: { at: string; label: string; detail: string }[] = [];
  out.push({ at: order.created_at, label: "计划/委托创建", detail: `${order.side} ${order.quantity} @ ${order.price ?? "市价"}` });
  if (order.status === "WORKING" || order.status === "PARTIAL" || order.status === "FILLED") {
    out.push({ at: order.created_at, label: "已报单", detail: `客户订单号 ${order.client_order_id}` });
  }
  for (const f of fills) {
    out.push({ at: f.occurred_at, label: "成交", detail: `${f.quantity} @ ${f.price}，费用 ${f.fee} ${f.fee_currency}` });
  }
  if (order.status === "CANCELLED") out.push({ at: order.updated_at, label: "已撤销", detail: order.reason ?? "撤单" });
  if (order.status === "REJECTED") out.push({ at: order.updated_at, label: "已拒绝", detail: order.reason ?? "拒绝" });
  if (order.status === "UNKNOWN") out.push({ at: order.updated_at, label: "状态未知", detail: "需先对账，禁止重发" });
  return out.sort((a, b) => (a.at < b.at ? -1 : 1));
}

export function PositionsPage() {
  const { market, environment, accountId } = useMarket();
  const { user } = useAuth();
  const config = MARKET_CONFIG[market];
  const qc = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = searchParams.get("tab") ?? "positions";
  const [error, setError] = React.useState<string | null>(null);
  const [message, setMessage] = React.useState<string | null>(null);
  const [selectedOrder, setSelectedOrder] = React.useState<string | null>(null);
  const [statusFilter, setStatusFilter] = React.useState("");
  const [action, setAction] = React.useState<{ kind: "pause" | "resume" | "cancel" | "exit"; id: string; label: string; description: React.ReactNode } | null>(null);
  const [exitPrice, setExitPrice] = React.useState("");
  const [reason, setReason] = React.useState("");
  const idemRef = React.useRef(newIdempotencyKey());

  const accountsQuery = useQuery<AccountSummary[]>({
    queryKey: useScopedQueryKey("accounts"),
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts`, { environment, accountId }),
  });
  const accounts = accountsQuery.data ?? [];
  const current = accounts.find((a) => a.id === accountId) ?? accounts[0];

  const positionsKey = useScopedQueryKey("positions", { account: current?.id });
  const positionsQuery = useQuery<{ items: Position[] }>({
    queryKey: positionsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts/${current!.id}/positions`, { environment, accountId: current!.id }),
    enabled: !!current,
  });
  const ordersKey = useScopedQueryKey("orders", { account: current?.id, status: statusFilter });
  const ordersQuery = useQuery<{ items: Order[] }>({
    queryKey: ordersKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts/${current!.id}/orders${statusFilter ? `?status=${statusFilter}` : ""}`, { environment, accountId: current!.id }),
    enabled: !!current,
  });
  const ledgerKey = useScopedQueryKey("ledger", { account: current?.id });
  const ledgerQuery = useQuery<{ cash: string; items: LedgerEntry[] }>({
    queryKey: ledgerKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/accounts/${current!.id}/ledger`, { environment, accountId: current!.id }),
    enabled: !!current,
  });
  const orderDetailQuery = useQuery<Order>({
    queryKey: useScopedQueryKey("order-detail", { id: selectedOrder }),
    queryFn: () => apiRequest(`${marketPrefix(market)}/orders/${selectedOrder}`, { environment, accountId }),
    enabled: !!selectedOrder,
  });
  const fillsQuery = useQuery<{ items: Fill[] }>({
    queryKey: useScopedQueryKey("order-fills", { id: selectedOrder }),
    queryFn: () => apiRequest(`${marketPrefix(market)}/orders/${selectedOrder}/fills`, { environment, accountId }),
    enabled: !!selectedOrder,
  });

  useMarketEvents({
    enabled: true,
    market,
    environment,
    accountId,
    generation: 0,
    onEvent: (ev) => {
      if (["order.changed", "position.changed", "deployment.changed"].includes(ev.type)) {
        qc.invalidateQueries({ queryKey: positionsKey });
        qc.invalidateQueries({ queryKey: ordersKey });
        qc.invalidateQueries({ queryKey: ledgerKey });
        if (selectedOrder) {
          qc.invalidateQueries({ queryKey: useScopedQueryKey("order-detail", { id: selectedOrder }) });
        }
      }
    },
  });

  const refresh = () => {
    qc.invalidateQueries({ queryKey: positionsKey });
    qc.invalidateQueries({ queryKey: ordersKey });
    qc.invalidateQueries({ queryKey: ledgerKey });
    qc.invalidateQueries({ queryKey: useScopedQueryKey("accounts") });
    qc.invalidateQueries({ queryKey: useScopedQueryKey("overview") });
  };

  const actionMutation = useMutation({
    mutationFn: async () => {
      if (!action || !current) throw new Error("无操作");
      const key = idemRef.current;
      if (action.kind === "pause") {
        return apiRequest(`${marketPrefix(market)}/accounts/${current.id}/pause`, { method: "POST", body: { reason }, environment, accountId: current.id, idempotencyKey: key });
      }
      if (action.kind === "resume") {
        return apiRequest(`${marketPrefix(market)}/accounts/${current.id}/resume`, { method: "POST", body: {}, environment, accountId: current.id, idempotencyKey: key });
      }
      if (action.kind === "cancel") {
        return apiRequest(`${marketPrefix(market)}/orders/${action.id}/cancel`, { method: "POST", body: {}, environment, accountId, idempotencyKey: key });
      }
      return apiRequest(`${marketPrefix(market)}/positions/${action.id}/exit`, {
        method: "POST",
        body: { reason: reason || "MANUAL", price: exitPrice || undefined },
        environment,
        accountId,
        idempotencyKey: key,
      });
    },
    onSuccess: (res: any) => {
      idemRef.current = newIdempotencyKey();
      if (action?.kind === "exit") {
        const result = res?.result?.status;
        setMessage(result === "EXIT_BLOCKED" ? "退出请求已受理但受阻：持仓保留，等待可执行窗口复核" : `退出请求已提交（状态 ${result ?? "已受理"}），不代表已成交`);
      } else if (action?.kind === "cancel") {
        setMessage("撤单请求已提交，请以订单状态与成交回报为准");
      } else if (action?.kind === "pause") {
        setMessage("账户已暂停新仓；保护与已有持仓保持不变，不会自动平仓");
      } else {
        setMessage("账户已恢复运行");
      }
      setError(null);
      setAction(null);
      setReason("");
      setExitPrice("");
      refresh();
    },
    onError: (e: any) => {
      setError(e.code === "ORDER_UNKNOWN" ? "订单状态未知，需先对账，不能自动撤销或重发" : e.code === "RESUME_BLOCKED" ? "恢复前检查未通过：请先解决对账差异并确认行情连接" : e.message);
      setAction(null);
    },
  });

  const positions = positionsQuery.data?.items ?? [];
  const orders = ordersQuery.data?.items ?? [];
  const ledger = ledgerQuery.data;
  const selected = orderDetailQuery.data;
  const fills = fillsQuery.data?.items ?? [];

  if (!current) {
    return (
      <div className="flex flex-col gap-4">
        <h1 className="text-lg font-semibold">{config.label} · 持仓与委托</h1>
        <Empty title="当前市场尚无模拟账户" description="管理员可在「配置与审计」中创建模拟账户并设置限额。" />
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-lg font-semibold">{config.label} · 持仓与委托</h1>
        <span className="text-xs text-[var(--muted-fg)]">
          账户 {current.name} · {current.currency}
        </span>
        {current.paused && <Badge tone="warning">已暂停新仓：{current.pause_reason ?? "—"}</Badge>}
        <div className="ml-auto flex gap-2">
          {can(user, "pause_resume") && !current.paused && (
            <Button
              size="sm"
              variant="outline"
              onClick={() =>
                setAction({
                  kind: "pause",
                  id: current.id,
                  label: "暂停新仓",
                  description: (
                    <div className="flex flex-col gap-1">
                      <p>市场 {config.label} · 账户 {current.name}</p>
                      <p>影响：阻止新报入场委托，保留保护与已有持仓，不自动平仓；另一账户持续运行。</p>
                    </div>
                  ),
                })
              }
            >
              暂停新仓
            </Button>
          )}
          {can(user, "pause_resume") && current.paused && (
            <Button
              size="sm"
              onClick={() =>
                setAction({
                  kind: "resume",
                  id: current.id,
                  label: "恢复运行",
                  description: (
                    <div className="flex flex-col gap-1">
                      <p>市场 {config.label} · 账户 {current.name}</p>
                      <p>恢复前会检查行情连接、对账差异与保护状态；检查未通过将保持暂停。</p>
                    </div>
                  ),
                })
              }
            >
              恢复运行
            </Button>
          )}
        </div>
      </div>

      {error && <Alert tone="destructive">{error}</Alert>}
      {message && <Alert tone="success">{message}</Alert>}

      <Tabs
        value={tab}
        onValueChange={(v) => {
          const next = new URLSearchParams(searchParams);
          next.set("tab", v);
          setSearchParams(next, { replace: true });
        }}
        items={[
          { value: "positions", label: `持仓（${positions.length}）` },
          { value: "orders", label: `委托（${orders.length}）` },
          { value: "ledger", label: "账本" },
        ]}
      />

      {tab === "positions" && (
        <Card>
          <CardHeader>
            <CardTitle>持仓、保护与受阻退出</CardTitle>
            <CardDescription>高亮未保护与受阻数量；可用量按市场规则（A 股 T+1）。</CardDescription>
          </CardHeader>
          <CardContent>
            {positionsQuery.isLoading ? (
              <Skeleton className="h-24 w-full" />
            ) : positionsQuery.isError ? (
              <Alert tone="destructive">持仓加载失败</Alert>
            ) : positions.length === 0 ? (
              <Empty title="无持仓" description="成交后持仓会显示在这里。" />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>标的</TableHead>
                    <TableHead>归属</TableHead>
                    <TableHead>数量 / 可用 / 冻结</TableHead>
                    <TableHead>成本 / 现价 / 浮盈亏</TableHead>
                    <TableHead>止损 / 目标</TableHead>
                    <TableHead>保护</TableHead>
                    <TableHead>状态</TableHead>
                    <TableHead>操作</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {positions.map((p) => (
                    <TableRow key={p.id} className={p.exit_blocked || p.protection_status === "UNAVAILABLE" ? "bg-[var(--warning)]/10" : ""}>
                      <TableCell>
                        <p className="text-sm font-medium">{p.symbol}</p>
                        <p className="text-xs text-[var(--muted-fg)]">策略 {p.strategy}</p>
                      </TableCell>
                      <TableCell className="text-xs">
                        <p>{current.name}</p>
                        <p className="text-[var(--muted-fg)]">{p.deployment_id ?? "手动"}</p>
                      </TableCell>
                      <TableCell className="num text-xs">
                        <p>{formatNumber(p.quantity, 4)}</p>
                        <p className="text-[var(--muted-fg)]">
                          可用 {formatNumber(p.available_quantity, 4)} · 冻结 {formatNumber(p.frozen_quantity, 4)}
                        </p>
                      </TableCell>
                      <TableCell className="num text-xs">
                        <p>{formatNumber(p.avg_cost, config.priceDecimals)}</p>
                        <p className="text-[var(--muted-fg)]">
                          现价 {p.mark_price ? formatNumber(p.mark_price, config.priceDecimals) : "—"} · 浮盈亏 {p.unrealized_pnl ? formatNumber(p.unrealized_pnl, 2) : "—"}
                        </p>
                      </TableCell>
                      <TableCell className="num text-xs">
                        <p>止损 {p.stop_price ? formatNumber(p.stop_price, config.priceDecimals) : "—"}</p>
                        <p className="text-[var(--muted-fg)]">目标 {p.target_price ? formatNumber(p.target_price, config.priceDecimals) : "—"}</p>
                      </TableCell>
                      <TableCell className="text-xs">
                        <Badge tone={p.protection_status === "ACTIVE" ? "success" : p.protection_status === "UNAVAILABLE" ? "destructive" : "warning"}>
                          {PROTECTION_LABEL[p.protection_status] ?? p.protection_status}
                        </Badge>
                        <p className="mt-1 text-[var(--muted-fg)]">
                          {p.protection_source} · 数量 {formatNumber(p.protection_quantity, 4)}
                        </p>
                        <p className="text-[var(--muted-fg)]">核验 {formatTime(p.last_verified_at, config.timezone)}</p>
                      </TableCell>
                      <TableCell className="text-xs">
                        {p.exit_blocked ? (
                          <Badge tone="warning">受阻退出：{p.exit_block_reason ?? "T_PLUS_ONE"}</Badge>
                        ) : (
                          <Badge tone="success">正常</Badge>
                        )}
                        {p.exit_blocked && (
                          <p className="mt-1 text-[var(--muted-fg)]">待退出 {formatNumber(p.quantity, 4)}</p>
                        )}
                      </TableCell>
                      <TableCell>
                        {can(user, "request_exit") && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => {
                              setExitPrice(p.stop_price ?? p.mark_price ?? p.avg_cost);
                              setReason("MANUAL");
                              setAction({
                                kind: "exit",
                                id: p.id,
                                label: "请求退出",
                                description: (
                                  <div className="flex flex-col gap-1">
                                    <p>市场 {config.label} · 账户 {current.name} · 标的 {p.symbol}</p>
                                    <p>数量 {p.available_quantity}（可用）；若不可卖将保留仓位并标记受阻，重复请求不会重复卖出。</p>
                                  </div>
                                ),
                              });
                            }}
                          >
                            请求退出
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

      {tab === "orders" && (
        <>
          <div className="flex items-center gap-2">
            <Select aria-label="状态筛选" className="w-40" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
              <option value="">全部状态</option>
              {Object.entries(ORDER_STATUS_LABEL).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </Select>
          </div>
          <div className="grid gap-4 lg:grid-cols-5">
            <Card className="lg:col-span-3">
              <CardHeader>
                <CardTitle>订单列表</CardTitle>
                <CardDescription>计划、委托、成交与撤销分开显示；支持按状态检索。</CardDescription>
              </CardHeader>
              <CardContent>
                {ordersQuery.isLoading ? (
                  <Skeleton className="h-24 w-full" />
                ) : ordersQuery.isError ? (
                  <Alert tone="destructive">委托加载失败</Alert>
                ) : orders.length === 0 ? (
                  <Empty title="暂无委托" description="模拟成交后委托记录会显示在这里。" />
                ) : (
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>时间</TableHead>
                        <TableHead>归属</TableHead>
                        <TableHead>方向</TableHead>
                        <TableHead>数量 / 成交</TableHead>
                        <TableHead>价格</TableHead>
                        <TableHead>状态</TableHead>
                        <TableHead>操作</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {orders.map((o) => (
                        <TableRow key={o.id} className="cursor-pointer" onClick={() => setSelectedOrder(o.id)}>
                          <TableCell className="text-xs">{formatTime(o.created_at, config.timezone)}</TableCell>
                          <TableCell className="text-xs">
                            <p>{o.strategy}</p>
                            <p className="text-[var(--muted-fg)]">{o.deployment_id ?? "手动"}</p>
                          </TableCell>
                          <TableCell>
                            <Badge tone={o.side === "BUY" ? "success" : "warning"}>{o.side === "BUY" ? "买入" : "卖出"}</Badge>
                          </TableCell>
                          <TableCell className="num text-xs">
                            {formatNumber(o.filled_quantity, 4)} / {formatNumber(o.quantity, 4)}
                          </TableCell>
                          <TableCell className="num text-xs">{o.price ? formatNumber(o.price, config.priceDecimals) : "—"}</TableCell>
                          <TableCell>
                            <Badge tone={ORDER_STATUS_TONE[o.status] ?? "muted"}>{ORDER_STATUS_LABEL[o.status] ?? o.status}</Badge>
                            {o.reason && <p className="mt-1 text-xs text-[var(--muted-fg)]">{o.reason}</p>}
                          </TableCell>
                          <TableCell>
                            {can(user, "cancel_order") && ["WORKING", "PARTIAL", "SUBMITTING"].includes(o.status) && (
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setAction({
                                    kind: "cancel",
                                    id: o.id,
                                    label: "撤销未成交委托",
                                    description: (
                                      <div className="flex flex-col gap-1">
                                        <p>市场 {config.label} · 账户 {current.name}</p>
                                        <p>
                                          方向 {o.side} · 委托 {o.quantity} · 已成交 {o.filled_quantity} · 剩余{" "}
                                          {formatNumber(Number(o.quantity) - Number(o.filled_quantity), 4)}
                                        </p>
                                        <p>仅撤剩余数量，已成交部分保留；撤单期间迟到成交仍会入账。</p>
                                      </div>
                                    ),
                                  });
                                }}
                              >
                                撤单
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
            <Card className="lg:col-span-2">
              <CardHeader>
                <CardTitle>订单时间线</CardTitle>
                <CardDescription>{selected ? selected.client_order_id : "选择左侧订单查看"}</CardDescription>
              </CardHeader>
              <CardContent>
                {!selectedOrder ? (
                  <Empty title="未选择订单" description="点击左侧订单查看计划、委托、成交与撤销时间线。" />
                ) : orderDetailQuery.isLoading ? (
                  <Skeleton className="h-32 w-full" />
                ) : !selected ? (
                  <Alert tone="destructive">订单加载失败</Alert>
                ) : (
                  <div className="flex flex-col gap-3">
                    <div className="flex flex-wrap gap-2 text-xs">
                      <Badge tone={ORDER_STATUS_TONE[selected.status] ?? "muted"}>{ORDER_STATUS_LABEL[selected.status] ?? selected.status}</Badge>
                      <span>客户订单号 {selected.client_order_id}</span>
                      <span>版本 v{selected.version}</span>
                    </div>
                    <ol className="flex flex-col gap-2 border-l border-[var(--border)] pl-3 text-xs">
                      {orderTimeline(selected, fills).map((t, i) => (
                        <li key={i}>
                          <p className="font-medium">{t.label}</p>
                          <p className="text-[var(--muted-fg)]">
                            {formatTime(t.at, config.timezone)} · {t.detail}
                          </p>
                        </li>
                      ))}
                    </ol>
                    {fillsQuery.isLoading ? (
                      <Skeleton className="h-12 w-full" />
                    ) : (
                      <div>
                        <p className="mb-1 text-xs font-medium text-[var(--muted-fg)]">成交回报（{fills.length}）</p>
                        {fills.length === 0 ? (
                          <p className="text-xs text-[var(--muted-fg)]">暂无成交</p>
                        ) : (
                          <Table>
                            <TableHeader>
                              <TableRow>
                                <TableHead>时间</TableHead>
                                <TableHead>数量</TableHead>
                                <TableHead>价格</TableHead>
                                <TableHead>费用</TableHead>
                              </TableRow>
                            </TableHeader>
                            <TableBody>
                              {fills.map((f) => (
                                <TableRow key={f.id}>
                                  <TableCell className="text-xs">{formatTime(f.occurred_at, config.timezone)}</TableCell>
                                  <TableCell className="num text-xs">{formatNumber(f.quantity, 4)}</TableCell>
                                  <TableCell className="num text-xs">{formatNumber(f.price, config.priceDecimals)}</TableCell>
                                  <TableCell className="num text-xs">
                                    {formatNumber(f.fee, 4)} {f.fee_currency}
                                  </TableCell>
                                </TableRow>
                              ))}
                            </TableBody>
                          </Table>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </CardContent>
            </Card>
          </div>
        </>
      )}

      {tab === "ledger" && (
        <Card>
          <CardHeader>
            <CardTitle>账户账本</CardTitle>
            <CardDescription>现金余额 {ledger ? `${formatNumber(ledger.cash, 2)} ${current.currency}` : "—"}；只追加，不修改历史。</CardDescription>
          </CardHeader>
          <CardContent>
            {ledgerQuery.isLoading ? (
              <Skeleton className="h-24 w-full" />
            ) : ledgerQuery.isError ? (
              <Alert tone="destructive">账本加载失败</Alert>
            ) : (ledger?.items.length ?? 0) === 0 ? (
              <Empty title="暂无账本记录" description="期初入账与成交会写入账本。" />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>序号</TableHead>
                    <TableHead>时间</TableHead>
                    <TableHead>类型</TableHead>
                    <TableHead>币种</TableHead>
                    <TableHead>数量</TableHead>
                    <TableHead>金额</TableHead>
                    <TableHead>余额</TableHead>
                    <TableHead>明细</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {ledger!.items.map((e) => (
                    <TableRow key={e.seq}>
                      <TableCell className="num text-xs">{e.seq}</TableCell>
                      <TableCell className="text-xs">{formatTime(e.created_at, config.timezone)}</TableCell>
                      <TableCell className="text-xs">{e.entry_type}</TableCell>
                      <TableCell className="text-xs">{e.currency || "—"}</TableCell>
                      <TableCell className="num text-xs">{formatNumber(e.quantity, 4)}</TableCell>
                      <TableCell className="num text-xs">{formatNumber(e.amount, 4)}</TableCell>
                      <TableCell className="num text-xs">{e.balance_after ? formatNumber(e.balance_after, 2) : "—"}</TableCell>
                      <TableCell className="max-w-48 truncate text-xs" title={JSON.stringify(e.detail)}>
                        {JSON.stringify(e.detail)}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>
        </Card>
      )}

      <AlertDialog
        open={!!action}
        onOpenChange={(v) => {
          if (!v) setAction(null);
        }}
        title={action?.label ?? ""}
        description={
          <div className="flex flex-col gap-3">
            {action?.description}
            {action?.kind === "exit" && (
              <Field label="触发价格">
                <Input value={exitPrice} onChange={(e) => setExitPrice(e.target.value)} inputMode="decimal" />
              </Field>
            )}
            {(action?.kind === "pause" || action?.kind === "exit") && (
              <Field label="原因">
                <Textarea value={reason} onChange={(e) => setReason(e.target.value)} placeholder="填写处置原因" />
              </Field>
            )}
            <p className="text-xs text-[var(--muted-fg)]">操作请求成功后仅表示已受理，是否成交以订单与持仓回报为准。</p>
          </div>
        }
        confirmLabel={action?.label ?? "确认"}
        destructive={action?.kind === "pause" || action?.kind === "exit"}
        onConfirm={() => actionMutation.mutate()}
      />
    </div>
  );
}
