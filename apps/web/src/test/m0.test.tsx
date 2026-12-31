import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { MARKET_CONFIG, formatSigned } from "@/markets/config";
import { cn } from "@/components/ui/cn";
import { Badge } from "@/components/ui/badge";

describe("market config", () => {
  it("defines separate configs for cn and crypto", () => {
    expect(MARKET_CONFIG.cn.currency).toBe("CNY");
    expect(MARKET_CONFIG.crypto.currency).toBe("USDT");
    expect(MARKET_CONFIG.cn.nav).toHaveLength(6);
    expect(MARKET_CONFIG.crypto.nav).toHaveLength(6);
  });

  it("formats signed values and merges classes", () => {
    expect(formatSigned(1.5)).toBe("+1.50");
    expect(formatSigned(-2)).toBe("-2.00");
    expect(cn("a", "b")).toBe("a b");
  });

  it("renders a badge", () => {
    render(<Badge tone="success">在线</Badge>);
    expect(screen.getByText("在线")).toBeInTheDocument();
  });
});
