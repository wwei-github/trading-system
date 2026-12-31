import { useNavigate } from "react-router-dom";
import { MARKET_CONFIG } from "@/markets/config";
import { useMarket } from "@/app/market-context";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";

export function MarketHome() {
  const { market } = useMarket();
  const navigate = useNavigate();
  const config = MARKET_CONFIG[market];
  return (
    <div className="grid gap-4 md:grid-cols-2">
      <Card>
        <CardHeader>
          <CardTitle>{config.label}专区</CardTitle>
          <CardDescription>{config.description}</CardDescription>
        </CardHeader>
        <CardContent className="text-sm text-[var(--muted-fg)]">
          <p>慢周期 {config.slowTimeframe}，快周期 {config.fastTimeframe}，计价 {config.currency}。</p>
          <button className="mt-3 text-sm underline" onClick={() => navigate(`/${market}/overview`)}>
            进入总览
          </button>
        </CardContent>
      </Card>
    </div>
  );
}
