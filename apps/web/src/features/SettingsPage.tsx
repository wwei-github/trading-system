import { useMarket } from "@/app/market-context";
import { MARKET_CONFIG } from "@/markets/config";
import { StrategySettings, RiskPreviewPanel } from "@/features/StrategySettings";
import { DeploymentPanel, FeedPanel, PaperAccountPanel, ReconcilePanel } from "@/features/PaperPanels";
import { LiveConnectionPanel, LiveDeploymentPanel } from "@/features/LivePanels";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";

export function SettingsPage() {
  const { market } = useMarket();
  const config = MARKET_CONFIG[market];
  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-lg font-semibold">{config.label} · 配置与审计</h1>
        <p className="text-sm text-[var(--muted-fg)]">策略版本、风险参数与操作记录均按市场隔离。</p>
      </div>
      <StrategySettings />
      <LiveConnectionPanel />
      <LiveDeploymentPanel />
      <PaperAccountPanel />
      <FeedPanel />
      <DeploymentPanel />
      <ReconcilePanel />
      <RiskPreviewPanel />
      <Card>
        <CardHeader>
          <CardTitle>市场规则</CardTitle>
          <CardDescription>{config.timezone}</CardDescription>
        </CardHeader>
        <CardContent className="text-sm text-[var(--muted-fg)]">
          {market === "cn"
            ? "沪深普通 A 股现金账户：T+1、涨跌停、交易日历、复权与停复牌；只开多仓。"
            : "无杠杆现货：连续 7×24 时钟、按币种入账与扣费、最小名义金额与数量精度；只开多仓。"}
        </CardContent>
      </Card>
    </div>
  );
}
