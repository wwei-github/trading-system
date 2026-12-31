import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { diffLimits, feedStatusTone, type Limits } from "@/features/PaperPanels";
import { sectionState } from "@/features/OverviewPage";
import { orderTimeline, ORDER_STATUS_LABEL, PROTECTION_LABEL } from "@/features/PositionsPage";
import { alertDuration, alertTarget, type AlertItem } from "@/features/RiskPage";
import { Badge } from "@/components/ui/badge";

describe("M3 helpers", () => {
  it("diffs limits before/after", () => {
    const before: Limits = { max_account_risk: "10000", max_single_risk: "1000", slippage: "0.01" };
    const after: Limits = { max_account_risk: "20000", max_single_risk: "1000", slippage: "0.01" };
    const diff = diffLimits(before, after);
    expect(diff).toHaveLength(1);
    expect(diff[0]).toMatchObject({ key: "max_account_risk", before: "10000", after: "20000" });
  });

  it("maps feed status to tones and distinguishes maintenance", () => {
    expect(feedStatusTone("CONNECTED", false)).toBe("success");
    expect(feedStatusTone("DISCONNECTED", true)).toBe("destructive");
    expect(feedStatusTone("MAINTENANCE", true)).toBe("warning");
    expect(feedStatusTone("REPAIRING", true)).toBe("warning");
  });

  it("distinguishes empty, unavailable and error sections", () => {
    expect(sectionState({ available: true, count: 0 }, "无持仓")).toEqual({ kind: "empty", text: "无持仓" });
    expect(sectionState({ available: false, reason: "NO_ACCOUNT" }, "无持仓")).toEqual({ kind: "unavailable", text: "无账户" });
    expect(sectionState(undefined, "无持仓")).toEqual({ kind: "error", text: "接口失败" });
    expect(sectionState({ available: true, count: 3 }, "无持仓")).toEqual({ kind: "ok", text: "3" });
  });

  it("builds order timeline with fills, cancel and unknown states", () => {
    const base: any = {
      id: "ord_1",
      side: "BUY",
      quantity: "100",
      filled_quantity: "40",
      price: "10.00",
      status: "PARTIAL",
      client_order_id: "ts-1",
      reason: null,
      version: 1,
      detail: {},
      created_at: "2026-01-01T01:00:00Z",
      updated_at: "2026-01-01T01:01:00Z",
    };
    const fill: any = { id: "f1", order_id: "ord_1", venue_fill_id: "vf", quantity: "40", price: "10.00", fee: "5", fee_currency: "CNY", occurred_at: "2026-01-01T01:00:30Z" };
    const timeline = orderTimeline(base, [fill]);
    expect(timeline.map((t) => t.label)).toEqual(["计划/委托创建", "已报单", "成交"]);
    const cancelled = orderTimeline({ ...base, status: "CANCELLED", reason: "manual" }, [fill]);
    expect(cancelled.some((t) => t.label === "已撤销")).toBe(true);
    const unknown = orderTimeline({ ...base, status: "UNKNOWN" }, []);
    expect(unknown.some((t) => t.label === "状态未知")).toBe(true);
  });

  it("maps alert to target and duration", () => {
    const alert: AlertItem = {
      id: "alt_1",
      market: "cn",
      account_id: null,
      alert_key: "cn:feed:feed_1",
      alert_type: "FEED_DISCONNECTED",
      severity: "CRITICAL",
      resource_type: "feed",
      resource_id: "feed_1",
      message: "行情断流",
      count: 1,
      status: "ACTIVE",
      first_seen_at: "2026-01-01T00:00:00Z",
      last_seen_at: "2026-01-01T00:00:00Z",
      acked_by: null,
      acked_at: null,
      resolved_at: null,
      timeline: [],
    };
    expect(alertTarget(alert, "cn")).toBe("/cn/overview");
    expect(alertTarget({ ...alert, resource_type: "position", resource_id: "pos_1" }, "crypto")).toBe("/crypto/positions");
    expect(alertTarget({ ...alert, resource_type: "reconciliation" }, "cn")).toBe("/cn/risk?tab=reconcile");
    const now = new Date("2026-01-01T00:05:00Z").getTime();
    expect(alertDuration(alert, now)).toBe("5 分钟");
    expect(alertDuration({ ...alert, resolved_at: "2026-01-01T00:00:30Z" }, now)).toBe("30 秒");
  });

  it("renders status labels and badges", () => {
    expect(ORDER_STATUS_LABEL.FILLED).toBe("已成交");
    expect(PROTECTION_LABEL.UNAVAILABLE).toBe("未保护");
    render(
      <div>
        <Badge tone="destructive">未保护</Badge>
        <Badge tone="warning">受阻退出</Badge>
      </div>,
    );
    expect(screen.getByText("未保护")).toBeInTheDocument();
    expect(screen.getByText("受阻退出")).toBeInTheDocument();
  });
});
