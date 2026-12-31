/** 策略配置与版本管理（F16）与风险预览（F17）。 */
import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest, marketPrefix } from "@/api/client";
import { useMarket } from "@/app/market-context";
import { useScopedQueryKey } from "@/data/queries";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, Empty, Field, Input, Select, Skeleton, Tabs } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

interface ParamRule {
  type: string;
  min?: number;
  max?: number;
  values?: string[];
  default: any;
  label: string;
  unit: string;
}

interface StrategyVersion {
  id: string;
  strategy: string;
  name: string;
  version: number;
  status: string;
  params: Record<string, any>;
  checksum: string;
  description: string;
  frozen_at: string | null;
}

const STRATEGY_LABEL: Record<string, string> = { A: "系统 A", B: "系统 B", PORTFOLIO: "A+B 组合" };

export function StrategySettings() {
  const { market, environment, accountId } = useMarket();
  const qc = useQueryClient();
  const [strategy, setStrategy] = React.useState("A");
  const [form, setForm] = React.useState<Record<string, any>>({});
  const [error, setError] = React.useState<string | null>(null);
  const [message, setMessage] = React.useState<string | null>(null);
  const [editingId, setEditingId] = React.useState<string | null>(null);
  const [refs, setRefs] = React.useState<{ A?: string; B?: string }>({});

  const catalogQuery = useQuery<any>({
    queryKey: useScopedQueryKey("strategy-catalog"),
    queryFn: () => apiRequest(`${marketPrefix(market)}/strategies`, { environment, accountId }),
  });
  const versionsKey = useScopedQueryKey("strategy-versions");
  const versionsQuery = useQuery<{ items: StrategyVersion[] }>({
    queryKey: versionsKey,
    queryFn: () => apiRequest(`${marketPrefix(market)}/strategy-versions`, { environment, accountId }),
  });
  const versions = versionsQuery.data?.items ?? [];
  const catalog = catalogQuery.data?.strategies ?? [];
  const current = catalog.find((s: any) => s.id === strategy);
  const rules: Record<string, ParamRule> = current?.params ?? {};

  React.useEffect(() => {
    const defaults: Record<string, any> = {};
    Object.entries(rules).forEach(([k, r]) => (defaults[k] = r.default));
    setForm(defaults);
  }, [strategy, catalogQuery.data]);

  const createMutation = useMutation({
    mutationFn: (payload: any) => apiRequest(`${marketPrefix(market)}/strategy-versions`, { method: "POST", body: payload, environment, accountId }),
    onSuccess: () => {
      setMessage("已创建草稿版本");
      setEditingId(null);
      qc.invalidateQueries({ queryKey: versionsKey });
    },
    onError: (e: any) => setError(e.message),
  });
  const patchMutation = useMutation({
    mutationFn: ({ id, params }: { id: string; params: any }) =>
      apiRequest(`${marketPrefix(market)}/strategy-versions/${id}`, { method: "PATCH", body: { params }, environment, accountId }),
    onSuccess: () => {
      setMessage("草稿已更新");
      setEditingId(null);
      qc.invalidateQueries({ queryKey: versionsKey });
    },
    onError: (e: any) => setError(e.message),
  });
  const freezeMutation = useMutation({
    mutationFn: (id: string) => apiRequest(`${marketPrefix(market)}/strategy-versions/${id}/freeze`, { method: "POST", body: {}, environment, accountId }),
    onSuccess: () => {
      setMessage("版本已冻结，变更需复制新版本");
      qc.invalidateQueries({ queryKey: versionsKey });
    },
    onError: (e: any) => setError(e.message),
  });

  const submit = () => {
    setError(null);
    setMessage(null);
    if (editingId) {
      patchMutation.mutate({ id: editingId, params: form });
    } else {
      const payload: any = { strategy, params: form };
      if (strategy === "PORTFOLIO") payload.references = refs;
      createMutation.mutate(payload);
    }
  };

  const startEdit = (v: StrategyVersion) => {
    setStrategy(v.strategy);
    setEditingId(v.id);
    setForm({ ...v.params });
    setError(null);
    setMessage(null);
  };

  return (
    <div className="flex flex-col gap-4">
      <Tabs
        value={strategy}
        onValueChange={(v) => {
          setStrategy(v);
          setEditingId(null);
          setError(null);
        }}
        items={[
          { value: "A", label: "系统 A" },
          { value: "B", label: "系统 B" },
          { value: "PORTFOLIO", label: "A+B 组合" },
        ]}
      />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>{editingId ? "编辑草稿" : "新建草稿"} · {STRATEGY_LABEL[strategy]}</CardTitle>
            <CardDescription>冻结后不可覆盖；进行中的实验不受草稿修改影响。</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            {Object.entries(rules).map(([key, rule]) => (
              <Field key={key} label={`${rule.label}${rule.unit ? `（${rule.unit}）` : ""}`} hint={rule.type === "enum" ? `可选：${rule.values?.join(" / ")}` : rule.min !== undefined ? `范围 ${rule.min} ~ ${rule.max}` : undefined}>
                {rule.type === "enum" ? (
                  <Select value={form[key] ?? ""} onChange={(e) => setForm({ ...form, [key]: e.target.value })}>
                    {rule.values?.map((v) => (
                      <option key={v} value={v}>
                        {v}
                      </option>
                    ))}
                  </Select>
                ) : rule.type === "bool" ? (
                  <input type="checkbox" checked={!!form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.checked })} />
                ) : (
                  <Input
                    type="number"
                    value={form[key] ?? ""}
                    onChange={(e) => setForm({ ...form, [key]: rule.type === "int" ? Number(e.target.value) : Number(e.target.value) })}
                  />
                )}
              </Field>
            ))}
            {strategy === "PORTFOLIO" && (
              <div className="grid grid-cols-2 gap-2">
                <Field label="引用 A 冻结版本">
                  <Select value={refs.A ?? ""} onChange={(e) => setRefs({ ...refs, A: e.target.value })}>
                    <option value="">自动选择最新</option>
                    {versions.filter((v) => v.strategy === "A" && v.status === "FROZEN").map((v) => (
                      <option key={v.id} value={v.id}>
                        {v.name} v{v.version}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="引用 B 冻结版本">
                  <Select value={refs.B ?? ""} onChange={(e) => setRefs({ ...refs, B: e.target.value })}>
                    <option value="">自动选择最新</option>
                    {versions.filter((v) => v.strategy === "B" && v.status === "FROZEN").map((v) => (
                      <option key={v.id} value={v.id}>
                        {v.name} v{v.version}
                      </option>
                    ))}
                  </Select>
                </Field>
              </div>
            )}
            {error && <Alert tone="destructive">{error}</Alert>}
            {message && <Alert tone="success">{message}</Alert>}
            <div className="flex gap-2">
              <Button onClick={submit} disabled={createMutation.isPending || patchMutation.isPending}>
                {editingId ? "保存草稿" : "创建草稿"}
              </Button>
              {editingId && (
                <Button variant="ghost" onClick={() => { setEditingId(null); setError(null); }}>
                  取消编辑
                </Button>
              )}
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>版本列表</CardTitle>
          </CardHeader>
          <CardContent>
            {versionsQuery.isLoading ? (
              <Skeleton className="h-24 w-full" />
            ) : versions.length === 0 ? (
              <Empty title="暂无策略版本" description="运行一次回测预检会自动生成默认冻结版本。" />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>策略</TableHead>
                    <TableHead>名称</TableHead>
                    <TableHead>版本</TableHead>
                    <TableHead>状态</TableHead>
                    <TableHead>参数</TableHead>
                    <TableHead>操作</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {versions.map((v) => (
                    <TableRow key={v.id}>
                      <TableCell>{STRATEGY_LABEL[v.strategy] ?? v.strategy}</TableCell>
                      <TableCell className="text-xs">{v.name}</TableCell>
                      <TableCell className="num text-xs">v{v.version}</TableCell>
                      <TableCell>
                        <Badge tone={v.status === "FROZEN" ? "success" : "warning"}>{v.status === "FROZEN" ? "已冻结" : "草稿"}</Badge>
                      </TableCell>
                      <TableCell className="max-w-48 truncate text-xs" title={JSON.stringify(v.params)}>
                        {JSON.stringify(v.params)}
                      </TableCell>
                      <TableCell className="flex gap-1">
                        {v.status === "DRAFT" && (
                          <>
                            <Button size="sm" variant="outline" onClick={() => startEdit(v)}>
                              编辑
                            </Button>
                            <Button size="sm" onClick={() => freezeMutation.mutate(v.id)}>
                              冻结
                            </Button>
                          </>
                        )}
                        {v.status === "FROZEN" && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => {
                              setStrategy(v.strategy);
                              setForm({ ...v.params });
                              setEditingId(null);
                            }}
                          >
                            复制为新版本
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
      </div>
    </div>
  );
}

export function RiskPreviewPanel() {
  const { market, environment, accountId } = useMarket();
  const [form, setForm] = React.useState({ budget: "1000", entry_price: "100", stop_price: "97.90", lot_size: market === "cn" ? "100" : "0.0001", slippage_per_unit: "0.10", fee_rate: "0", min_fee: "0", group_risk_limit: "", account_risk_limit: "" });
  const [result, setResult] = React.useState<any>(null);
  const [error, setError] = React.useState<string | null>(null);
  const preview = async () => {
    setError(null);
    try {
      const body: any = { ...form };
      if (!body.group_risk_limit) delete body.group_risk_limit;
      if (!body.account_risk_limit) delete body.account_risk_limit;
      const res = await apiRequest(`${marketPrefix(market)}/risk/preview`, { method: "POST", body, environment, accountId });
      setResult(res);
    } catch (e: any) {
      setError(e.message);
    }
  };
  return (
    <Card>
      <CardHeader>
        <CardTitle>风险预算预览</CardTitle>
        <CardDescription>展示计划数量如何计算；预览无下单效力。</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
          {[
            ["budget", "单笔预算"],
            ["entry_price", "入场估价"],
            ["stop_price", "计划止损"],
            ["lot_size", "数量步长"],
            ["slippage_per_unit", "单位滑点"],
            ["fee_rate", "费率"],
            ["min_fee", "最低费用"],
            ["group_risk_limit", "同组限额（可空）"],
          ].map(([key, label]) => (
            <Field key={key} label={label}>
              <Input value={(form as any)[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} />
            </Field>
          ))}
        </div>
        <div>
          <Button onClick={preview}>计算预览</Button>
        </div>
        {error && <Alert tone="destructive">{error}</Alert>}
        {result && (
          <Alert tone={result.reason ? "warning" : "success"} title={result.reason ? `拒绝原因：${result.reason}` : "可下单数量"}>
            数量 {result.quantity}，单位风险 {result.unit_risk}，总风险 {result.total_risk}，预估费用 {result.estimated_fee}。{result.notice}
          </Alert>
        )}
      </CardContent>
    </Card>
  );
}
