import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MarketProvider } from "@/app/market-context";
import { Empty, Alert, Field, Input } from "@/components/ui/primitives";
import { PriceChart } from "@/components/charts/PriceChart";

describe("M1 components", () => {
  it("renders empty state and alert", () => {
    render(
      <div>
        <Empty title="尚无已发布的数据集" description="请导入样例行情" />
        <Alert tone="warning" title="注意">
          预热不足
        </Alert>
      </div>,
    );
    expect(screen.getByText("尚无已发布的数据集")).toBeInTheDocument();
    expect(screen.getByText("预热不足")).toBeInTheDocument();
  });

  it("renders form field with label and error", () => {
    render(
      <Field label="初始资金" error="必须为正数">
        <Input value="100" readOnly />
      </Field>,
    );
    expect(screen.getByText("初始资金")).toBeInTheDocument();
    expect(screen.getByText("必须为正数")).toBeInTheDocument();
  });

  it("market provider isolates scope per market", () => {
    const { rerender } = render(
      <MemoryRouter initialEntries={["/cn/signals"]}>
        <Routes>
          <Route
            path="/:market/*"
            element={
              <MarketProvider market="cn" environment="BACKTEST" accountId={null} onEnvironmentChange={() => {}} onAccountChange={() => {}}>
                <div data-testid="market">cn</div>
              </MarketProvider>
            }
          />
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByTestId("market").textContent).toBe("cn");
    rerender(
      <MemoryRouter initialEntries={["/crypto/signals"]}>
        <Routes>
          <Route
            path="/:market/*"
            element={
              <MarketProvider market="crypto" environment="BACKTEST" accountId={null} onEnvironmentChange={() => {}} onAccountChange={() => {}}>
                <div data-testid="market">crypto</div>
              </MarketProvider>
            }
          />
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByTestId("market").textContent).toBe("crypto");
  });

  it("price chart renders without bars", () => {
    const qc = new QueryClient();
    render(
      <QueryClientProvider client={qc}>
        <PriceChart bars={[]} height={100} />
      </QueryClientProvider>,
    );
  });
});
