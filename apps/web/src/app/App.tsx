import * as React from "react";
import { Navigate, Outlet, Route, Routes, useLocation, useParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { AuthContext, useSession, type SessionUser } from "./auth";
import { MarketProvider } from "./market-context";
import { AppShell } from "./AppShell";
import { LoginPage } from "./LoginPage";
import { MarketHome } from "@/features/MarketHome";
import { OverviewPage } from "@/features/OverviewPage";
import { SignalsPage } from "@/features/SignalsPage";
import { BacktestsPage } from "@/features/BacktestsPage";
import { PositionsPage } from "@/features/PositionsPage";
import { RiskPage } from "@/features/RiskPage";
import { SettingsPage } from "@/features/SettingsPage";
import { Alert, Empty, Skeleton } from "@/components/ui/primitives";
import type { Environment, Market } from "@/api/client";

const VALID_MARKETS: Market[] = ["cn", "crypto"];
const ENV_STORAGE_KEY = "trading.environment";

function ProtectedLayout() {
  const { data: session, isLoading } = useSession();
  const location = useLocation();
  const qc = useQueryClient();

  React.useEffect(() => {
    if (!session) {
      qc.clear();
    }
  }, [session, qc]);

  if (isLoading) {
    return (
      <div className="flex h-full items-center justify-center">
        <Skeleton className="h-8 w-48" />
      </div>
    );
  }
  if (!session) {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  return (
    <AuthContext.Provider value={{ session, user: session.user }}>
      <Outlet />
    </AuthContext.Provider>
  );
}

function MarketRoute() {
  const { market } = useParams<{ market: string }>();
  const { user } = React.useContext(AuthContext);
  const location = useLocation();
  const [environment, setEnvironmentState] = React.useState<Environment>(
    () => (localStorage.getItem(ENV_STORAGE_KEY) as Environment) || "BACKTEST",
  );
  const storageKey = user ? `trading.account.${user.id}.${market}` : null;
  const [accountId, setAccountIdState] = React.useState<string | null>(() => (storageKey ? localStorage.getItem(storageKey) : null));

  React.useEffect(() => {
    setAccountIdState(storageKey ? localStorage.getItem(storageKey) : null);
  }, [storageKey]);

  const setEnvironment = (env: Environment) => {
    localStorage.setItem(ENV_STORAGE_KEY, env);
    setEnvironmentState(env);
  };
  const setAccountId = (id: string | null) => {
    if (storageKey) {
      if (id) localStorage.setItem(storageKey, id);
      else localStorage.removeItem(storageKey);
    }
    setAccountIdState(id);
  };

  if (!market || !VALID_MARKETS.includes(market as Market)) {
    return <Navigate to="/" replace />;
  }
  if (user && !user.markets.includes(market as Market)) {
    return (
      <div className="p-8">
        <Empty title="无权访问该市场" description="当前账号未获授权访问此专区，请返回已授权的专区。" />
      </div>
    );
  }
  return (
    <MarketProvider
      key={`${market}-${environment}-${accountId ?? "none"}`}
      market={market as Market}
      environment={environment}
      accountId={accountId}
      onEnvironmentChange={setEnvironment}
      onAccountChange={setAccountId}
    >
      <AppShell key={`${market}-${location.pathname.split("/")[3] ?? ""}`}>
        <Outlet />
      </AppShell>
    </MarketProvider>
  );
}

function MarketIndexRedirect() {
  const { user } = React.useContext(AuthContext);
  const target = user?.markets.includes("cn") ? "/cn/overview" : user?.markets[0] ? `/${user.markets[0]}/overview` : "/login";
  return <Navigate to={target} replace />;
}

function NotFound() {
  return (
    <div className="p-8">
      <Empty title="页面不存在" description="请检查地址，或返回当前专区总览。" />
    </div>
  );
}

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route element={<ProtectedLayout />}>
        <Route path="/" element={<MarketIndexRedirect />} />
        <Route path="/:market" element={<MarketRoute />}>
          <Route index element={<Navigate to="overview" replace />} />
          <Route path="overview" element={<OverviewPage />} />
          <Route path="signals" element={<SignalsPage />} />
          <Route path="signals/:decisionId" element={<SignalsPage />} />
          <Route path="backtests" element={<BacktestsPage />} />
          <Route path="backtests/:runId" element={<BacktestsPage />} />
          <Route path="positions" element={<PositionsPage />} />
          <Route path="risk" element={<RiskPage />} />
          <Route path="settings" element={<SettingsPage />} />
        </Route>
      </Route>
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}
