/** 市场上下文：路由中的 :market 是唯一来源；切换时重建业务区并递增订阅代次。 */
import * as React from "react";
import type { Environment, Market } from "@/api/client";

export interface MarketState {
  market: Market;
  environment: Environment;
  accountId: string | null;
  subscriptionGeneration: number;
  setEnvironment: (env: Environment) => void;
  setAccountId: (id: string | null) => void;
  bumpGeneration: () => void;
}

const MarketContext = React.createContext<MarketState | null>(null);

export function MarketProvider({
  market,
  environment,
  accountId,
  onEnvironmentChange,
  onAccountChange,
  children,
}: {
  market: Market;
  environment: Environment;
  accountId: string | null;
  onEnvironmentChange: (env: Environment) => void;
  onAccountChange: (id: string | null) => void;
  children: React.ReactNode;
}) {
  const generation = React.useRef(0);
  const [gen, setGen] = React.useState(0);
  const bumpGeneration = React.useCallback(() => {
    generation.current += 1;
    setGen(generation.current);
  }, []);
  const value: MarketState = {
    market,
    environment,
    accountId,
    subscriptionGeneration: gen,
    setEnvironment: onEnvironmentChange,
    setAccountId: onAccountChange,
    bumpGeneration,
  };
  return <MarketContext.Provider value={value}>{children}</MarketContext.Provider>;
}

export function useMarket() {
  const ctx = React.useContext(MarketContext);
  if (!ctx) throw new Error("useMarket must be used inside MarketProvider");
  return ctx;
}
