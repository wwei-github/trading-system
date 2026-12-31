/** 自选、最近浏览与列设置（F33）：按用户与市场隔离，区分应用级主题与市场级偏好。 */
import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest, marketPrefix } from "@/api/client";
import { useMarket } from "@/app/market-context";
import { useScopedQueryKey } from "@/data/queries";
import { MARKET_CONFIG, formatTime } from "@/markets/config";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, Empty, Field, Input, Select, Skeleton } from "@/components/ui/primitives";

export interface WatchlistItem {
  instrument_id: string;
  symbol: string | null;
  name: string | null;
  venue: string | null;
  status: string;
  tradable: boolean;
  status_note: string | null;
  group: string;
  sort: number;
  added_at?: string | null;
}

export interface Watchlist {
  id: string;
  market: string;
  name: string;
  version: number;
  items: WatchlistItem[];
  groups: string[];
  count: number;
  tradable_count: number;
}

export const DEFAULT_COLUMNS: Record<string, string[]> = {
  signals: ["time", "raw_signals", "regime", "selected", "stage", "reason"],
  backtests: ["run", "strategies", "status", "progress", "created_at", "actions"],
  positions: ["instrument", "owner", "quantity", "cost", "stop", "protection", "status", "actions"],
  watchlist: ["symbol", "name", "status", "group", "actions"],
};

export const COLUMN_LABELS: Record<string, Record<string, string>> = {
  signals: { time: "时间", raw_signals: "原始信号", regime: "环境", selected: "获选", stage: "阶段", reason: "原因" },
  backtests: { run: "运行", strategies: "策略", status: "状态", progress: "进度", created_at: "创建时间", actions: "操作" },
  positions: { instrument: "标的", owner: "归属", quantity: "数量", cost: "成本", stop: "止损", protection: "保护", status: "状态", actions: "操作" },
  watchlist: { symbol: "代码", name: "名称", status: "状态", group: "分组", actions: "操作" },
};

/** 切换自选条目：已存在则移除，不存在则追加（可带分组）。 */
export function toggleWatchlistItem(items: WatchlistItem[], instrumentId: string, group = "默认"): { instrument_id: string; group: string; sort: number }[] {
  const exists = items.some((i) => i.instrument_id === instrumentId);
  const base = exists ? items.filter((i) => i.instrument_id !== instrumentId) : [...items, { instrument_id: instrumentId, group, sort: items.length } as WatchlistItem];
  return base.map((i, idx) => ({ instrument_id: i.instrument_id, group: i.group || "默认", sort: idx }));
}

/** 调整条目排序（按分组后顺序重排 sort）。 */
export function moveWatchlistItem(items: WatchlistItem[], instrumentId: string, direction: -1 | 1): { instrument_id: string; group: string; sort: number }[] {
  const idx = items.findIndex((i) => i.instrument_id === instrumentId);
  if (idx < 0) return items.map((i, n) => ({ instrument_id: i.instrument_id, group: i.group || "默认", sort: n }));
  const next = idx + direction;
  const sorted = [...items].sort((a, b) => (a.group === b.group ? a.sort - b.sort : a.group.localeCompare(b.group)));
  const pos = sorted.findIndex((i) => i.instrument_id === instrumentId);
  const target = pos + direction;
  if (target < 0 || target >= sorted.length) {
    return sorted.map((i, n) => ({ instrument_id: i.instrument_id, group: i.group || "默认", sort: n }));
  }
  [sorted[pos], sorted[target]] = [sorted[target], sorted[pos]];
  return sorted.map((i, n) => ({ instrument_id: i.instrument_id, group: i.group || "默认", sort: n }));
}

/** 列设置：只保留当前可用列，未知列丢弃并标注。 */
export function sanitizeColumns(table: string, columns: string[]): { columns: string[]; dropped: string[] } {
  const allowed = DEFAULT_COLUMNS[table] ?? [];
  const kept = columns.filter((c) => allowed.includes(c));
  const dropped = columns.filter((c) => !allowed.includes(c));
  return { columns: kept.length ? kept : [...allowed], dropped };
}

export function WatchlistPanel({ activeInstrumentId, onSelect }: { activeInstrumentId?: string | null; onSelect?: (instrumentId: string) => void }) {
  const { market, environment, accountId } = useMarket();
  const config = MARKET_CONFIG[market];
  const qc = useQueryClient();
  const key = useScopedQueryKey("watchlists");
  const query = useQuery<{ items: Watchlist[] }>({
    queryKey: key,
    queryFn: () => apiRequest(`${marketPrefix(market)}/watchlists`, { environment, accountId }),
  });
  const [error, setError] = React.useState<string | null>(null);
  const [message, setMessage] = React.useState<string | null>(null);
  const [newName, setNewName] = React.useState("");
  const [groupName, setGroupName] = React.useState("默认");
  const lists = query.data?.items ?? [];
  const defaultList = lists[0] ?? null;

  const createMutation = useMutation({
    mutationFn: (name: string) => apiRequest(`${marketPrefix(market)}/watchlists`, { method: "POST", body: { name, items: [] }, environment, accountId }),
    onSuccess: () => {
      setMessage("已创建自选分组");
      setError(null);
      setNewName("");
      qc.invalidateQueries({ queryKey: key });
    },
    onError: (e: any) => setError(e.code === "WATCHLIST_EXISTS" ? "同名自选分组已存在" : e.message),
  });
  const updateMutation = useMutation({
    mutationFn: ({ id, items, version }: { id: string; items: { instrument_id: string; group: string; sort: number }[]; version: number }) =>
      apiRequest(`${marketPrefix(market)}/watchlists/${id}`, { method: "PUT", body: { items, version }, environment, accountId }),
    onSuccess: () => {
      setError(null);
      qc.invalidateQueries({ queryKey: key });
    },
    onError: (e: any) => setError(e.code === "VERSION_CONFLICT" ? "自选已被修改，请刷新后重试" : e.message),
  });

  const save = (list: Watchlist, items: { instrument_id: string; group: string; sort: number }[]) => {
    updateMutation.mutate({ id: list.id, items, version: list.version });
  };

  const starred = !!activeInstrumentId && (defaultList?.items.some((i) => i.instrument_id === activeInstrumentId) ?? false);

  return (
    <Card>
      <CardHeader>
        <CardTitle>自选与分组</CardTitle>
        <CardDescription>
          {config.label} 专区独立保存；A 股自选不会出现在现货搜索建议中；下架标的保留记录但不能成为新交易候选。
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error && <Alert tone="destructive">{error}</Alert>}
        {message && <Alert tone="success">{message}</Alert>}
        {activeInstrumentId && defaultList && (
          <div className="flex flex-wrap items-end gap-2">
            <Field label="分组">
              <Select className="w-32" value={groupName} onChange={(e) => setGroupName(e.target.value)}>
                {(defaultList.groups.length ? defaultList.groups : ["默认"]).map((g) => (
                  <option key={g} value={g}>
                    {g}
                  </option>
                ))}
                <option value="__new__">新建分组…</option>
              </Select>
            </Field>
            <Button
              size="sm"
              variant={starred ? "secondary" : "outline"}
              onClick={() => {
                const group = groupName === "__new__" ? "默认" : groupName;
                save(defaultList, toggleWatchlistItem(defaultList.items, activeInstrumentId, group));
              }}
            >
              {starred ? "★ 取消星标" : "☆ 加入自选"}
            </Button>
          </div>
        )}
        <div className="flex flex-wrap items-end gap-2">
          <Field label="新建自选分组" className="w-48">
            <Input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="例如 观察名单" />
          </Field>
          <Button size="sm" onClick={() => createMutation.mutate(newName)} disabled={!newName.trim() || createMutation.isPending}>
            创建分组
          </Button>
        </div>
        {query.isLoading ? (
          <Skeleton className="h-20 w-full" />
        ) : query.isError ? (
          <Alert tone="destructive">自选加载失败</Alert>
        ) : lists.length === 0 ? (
          <Empty title="尚无自选" description="创建分组后，可在行情与信号页星标常看标的。" />
        ) : (
          lists.map((list) => (
            <div key={list.id} className="flex flex-col gap-2 rounded-md border border-[var(--border)] p-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-sm font-medium">{list.name}</span>
                <Badge tone="muted">{list.count} 个</Badge>
                <Badge tone="success">可交易 {list.tradable_count}</Badge>
                <span className="text-xs text-[var(--muted-fg)]">v{list.version}</span>
              </div>
              {list.items.length === 0 ? (
                <p className="text-xs text-[var(--muted-fg)]">空分组</p>
              ) : (
                list.items.map((item) => (
                  <div key={item.instrument_id} className="flex flex-wrap items-center gap-2 text-xs">
                    <Badge tone="outline">{item.group}</Badge>
                    <button
                      className="font-medium underline-offset-2 hover:underline disabled:no-underline"
                      disabled={!item.tradable}
                      onClick={() => onSelect?.(item.instrument_id)}
                      title={item.status_note ?? ""}
                    >
                      {item.symbol ?? item.instrument_id} {item.name ?? ""}
                    </button>
                    {!item.tradable && <Badge tone="warning">{item.status_note ?? "不可交易"}</Badge>}
                    {item.tradable && <Badge tone="success">可交易</Badge>}
                    <div className="ml-auto flex gap-1">
                      <Button size="sm" variant="ghost" onClick={() => save(list, moveWatchlistItem(list.items, item.instrument_id, -1))}>
                        ↑
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => save(list, moveWatchlistItem(list.items, item.instrument_id, 1))}>
                        ↓
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => save(list, toggleWatchlistItem(list.items, item.instrument_id))}>
                        移除
                      </Button>
                    </div>
                  </div>
                ))
              )}
            </div>
          ))
        )}
      </CardContent>
    </Card>
  );
}

export function RecentViewsPanel({ onSelect }: { onSelect?: (instrumentId: string) => void }) {
  const { market, environment, accountId } = useMarket();
  const config = MARKET_CONFIG[market];
  const qc = useQueryClient();
  const key = useScopedQueryKey("recent-views");
  const query = useQuery<{ items: (WatchlistItem & { viewed_at: string })[] }>({
    queryKey: key,
    queryFn: () => apiRequest(`${marketPrefix(market)}/recent-views`, { environment, accountId }),
  });
  const clearMutation = useMutation({
    mutationFn: () => apiRequest(`${marketPrefix(market)}/recent-views`, { method: "DELETE", environment, accountId }),
    onSuccess: () => qc.invalidateQueries({ queryKey: key }),
  });
  const items = query.data?.items ?? [];
  return (
    <Card>
      <CardHeader>
        <CardTitle>最近浏览</CardTitle>
        <CardDescription>仅记录当前市场；清空本市场不影响另一市场。</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        {query.isLoading ? (
          <Skeleton className="h-12 w-full" />
        ) : items.length === 0 ? (
          <Empty title="暂无浏览记录" description="在行情与信号页选择标的后会记录在这里。" />
        ) : (
          <>
            <div className="flex flex-wrap gap-2">
              {items.map((i) => (
                <button key={i.instrument_id} className="rounded border border-[var(--border)] px-2 py-1 text-xs hover:bg-[var(--muted)]" onClick={() => onSelect?.(i.instrument_id)}>
                  {i.symbol} {i.name} · {formatTime(i.viewed_at, config.timezone)}
                </button>
              ))}
            </div>
            <div>
              <Button size="sm" variant="outline" onClick={() => clearMutation.mutate()} disabled={clearMutation.isPending}>
                清空本市场记录
              </Button>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}

interface PreferencePayload {
  schema_version: number;
  columns: Record<string, string[]>;
  filters: Record<string, unknown>;
  watchlist_sort: string;
  recent_limit: number;
}

export function ColumnSettingsPanel() {
  const { market, environment, accountId } = useMarket();
  const config = MARKET_CONFIG[market];
  const qc = useQueryClient();
  const key = useScopedQueryKey("preferences");
  const query = useQuery<{ market: string; payload: PreferencePayload; version: number; degraded: string[] }>({
    queryKey: key,
    queryFn: () => apiRequest(`${marketPrefix(market)}/preferences`, { environment, accountId }),
  });
  const [draft, setDraft] = React.useState<PreferencePayload | null>(null);
  const [message, setMessage] = React.useState<string | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const current = draft ?? query.data?.payload ?? null;
  const saveMutation = useMutation({
    mutationFn: (payload: PreferencePayload) => apiRequest(`${marketPrefix(market)}/preferences`, { method: "PUT", body: { payload }, environment, accountId }),
    onSuccess: (res: any) => {
      setMessage(res.degraded?.length ? `已保存；过期字段已降级：${res.degraded.join("、")}` : "偏好已保存");
      setError(null);
      setDraft(null);
      qc.invalidateQueries({ queryKey: key });
    },
    onError: (e: any) => setError(e.message),
  });

  if (query.isLoading) return <Skeleton className="h-24 w-full" />;
  if (query.isError || !current) return <Alert tone="destructive">偏好加载失败</Alert>;

  const toggle = (table: string, column: string) => {
    const cols = current.columns[table] ?? [];
    const next = cols.includes(column) ? cols.filter((c) => c !== column) : [...cols, column];
    const { columns } = sanitizeColumns(table, next);
    setDraft({ ...current, columns: { ...current.columns, [table]: columns } });
    setMessage(null);
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle>列设置与偏好</CardTitle>
        <CardDescription>市场级偏好按用户与市场隔离；主题属于应用级设置，保存在本地。</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error && <Alert tone="destructive">{error}</Alert>}
        {message && <Alert tone="success">{message}</Alert>}
        {query.data?.degraded?.length ? <Alert tone="warning">已降级字段：{query.data.degraded.join("、")}</Alert> : null}
        <div className="grid gap-3 md:grid-cols-2">
          {Object.entries(DEFAULT_COLUMNS).map(([table, all]) => (
            <div key={table} className="rounded-md border border-[var(--border)] p-2">
              <p className="mb-1 text-xs font-medium">{table === "signals" ? "信号表" : table === "backtests" ? "回测表" : table === "positions" ? "持仓表" : "自选表"}</p>
              <div className="flex flex-wrap gap-2">
                {all.map((col) => (
                  <label key={col} className="flex items-center gap-1 text-xs">
                    <input type="checkbox" checked={(current.columns[table] ?? []).includes(col)} onChange={() => toggle(table, col)} />
                    {COLUMN_LABELS[table]?.[col] ?? col}
                  </label>
                ))}
              </div>
            </div>
          ))}
        </div>
        <div className="flex gap-2">
          <Button size="sm" onClick={() => saveMutation.mutate(current)} disabled={saveMutation.isPending}>
            保存列设置
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              setDraft({ ...current, columns: Object.fromEntries(Object.entries(DEFAULT_COLUMNS).map(([k, v]) => [k, [...v]])), filters: {}, watchlist_sort: "manual", recent_limit: 10 });
              setMessage(null);
            }}
          >
            重置为默认
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
