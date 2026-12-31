import { useMarket } from "@/app/market-context";
import { MARKET_CONFIG } from "@/markets/config";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";

export function OverviewPage() {
  const { market } = useMarket();
  const config = MARKET_CONFIG[market];
  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-lg font-semibold">{config.label} · 总览</h1>
        <p className="text-sm text-[var(--muted-fg)]">{config.description}</p>
      </div>
      <div className="grid gap-3 md:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle>策略范围</CardTitle>
            <CardDescription>仅启用系统 A 与系统 B</CardDescription>
          </CardHeader>
          <CardContent className="text-sm">
            A · 波动率压缩后突破（{config.slowTimeframe}）<br />
            B · 趋势回调后恢复（{config.slowTimeframe} → {config.fastTimeframe}）
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>时钟</CardTitle>
            <CardDescription>{config.timezone}</CardDescription>
          </CardHeader>
          <CardContent className="text-sm">
            只开多仓，首版覆盖历史回测与模拟交易。
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>数据状态</CardTitle>
            <CardDescription>尚未导入行情</CardDescription>
          </CardHeader>
          <CardContent className="text-sm">
            前往「行情与信号」或「回测实验室」导入样例数据。
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
