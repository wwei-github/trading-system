import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { COLUMN_LABELS, DEFAULT_COLUMNS, moveWatchlistItem, sanitizeColumns, toggleWatchlistItem, type WatchlistItem } from "@/features/WatchlistPanel";
import { BBranchControls, B_BRANCHES, B_MODES, defaultCostScenarios, timelineSummary, validateWindows, type WindowSpec } from "@/features/ResearchPanels";

describe("M4 helpers", () => {
  it("toggles watchlist items and keeps order", () => {
    const items: WatchlistItem[] = [
      { instrument_id: "ins_1", symbol: "600519", name: "贵州茅台", venue: "SSE", status: "ACTIVE", tradable: true, status_note: null, group: "白酒", sort: 0 },
      { instrument_id: "ins_2", symbol: "000001", name: "平安银行", venue: "SZSE", status: "ACTIVE", tradable: true, status_note: null, group: "银行", sort: 1 },
    ];
    const removed = toggleWatchlistItem(items, "ins_1");
    expect(removed).toEqual([{ instrument_id: "ins_2", group: "银行", sort: 0 }]);
    const added = toggleWatchlistItem(items, "ins_3", "科技");
    expect(added[2]).toEqual({ instrument_id: "ins_3", group: "科技", sort: 2 });
    const moved = moveWatchlistItem(items, "ins_2", -1);
    expect(moved.map((i) => i.instrument_id)).toEqual(["ins_2", "ins_1"]);
  });

  it("sanitizes columns and drops unknown ones", () => {
    const res = sanitizeColumns("signals", ["time", "legacy", "reason"]);
    expect(res.columns).toEqual(["time", "reason"]);
    expect(res.dropped).toEqual(["legacy"]);
    expect(sanitizeColumns("signals", ["bogus"]).columns).toEqual(DEFAULT_COLUMNS.signals);
    expect(COLUMN_LABELS.positions.protection).toBe("保护");
  });

  it("validates windows for overlap and order", () => {
    const ok: WindowSpec[] = [
      { name: "research", role: "research", start_at: "2024-01-01T00:00:00Z", end_exclusive: "2024-06-01T00:00:00Z" },
      { name: "oos", role: "oos", start_at: "2024-06-01T00:00:00Z", end_exclusive: "2024-09-01T00:00:00Z" },
    ];
    expect(validateWindows(ok)).toBeNull();
    const overlap: WindowSpec[] = [
      { name: "research", role: "research", start_at: "2024-01-01T00:00:00Z", end_exclusive: "2024-06-01T00:00:00Z" },
      { name: "oos", role: "oos", start_at: "2024-05-01T00:00:00Z", end_exclusive: "2024-09-01T00:00:00Z" },
    ];
    expect(validateWindows(overlap)).toContain("重叠");
    const reversed: WindowSpec[] = [{ name: "bad", role: "research", start_at: "2024-06-01T00:00:00Z", end_exclusive: "2024-01-01T00:00:00Z" }];
    expect(validateWindows(reversed)).toContain("结束时间必须晚于开始时间");
  });

  it("summarizes B timeline events separately", () => {
    expect(
      timelineSummary({ kind: "b_signal", payload: { branch: "B0", mode: "trail", stage: "TOUCH", swing_center_at: "2024-02-01", confirmed_at: "2024-02-03" } }),
    ).toContain("摆动中心 2024-02-01");
    expect(timelineSummary({ kind: "b_signal", payload: { branch: "B1", mode: "fixed", swing_center: 42, confirmed_at: "2024-02-03", experiment_only: true } })).toContain("实验配置");
    expect(timelineSummary({ kind: "stop_moved", payload: { from: "110", to: "123", tightened_only: true, effective_from_bar: 5 } })).toContain("只收紧");
    expect(timelineSummary({ kind: "protection_active", payload: { stop: "123", effective_at: "2024-02-04" } })).toContain("保护生效");
  });

  it("provides default cost scenarios per market", () => {
    expect(defaultCostScenarios("cn")[0].fee_rate).toBe("0.0003");
    expect(defaultCostScenarios("crypto")[0].fee_rate).toBe("0.001");
    expect(defaultCostScenarios("cn")[1].slippage).toBe("0.02");
  });

  it("renders exclusive branch and exit controls", () => {
    render(<BBranchControls branch="B1" mode="trail" onChange={() => {}} />);
    expect(B_BRANCHES).toHaveLength(4);
    expect(B_MODES).toEqual(["fixed", "trail"]);
    const branches = screen.getAllByRole("radio", { name: /B[0-3]/ });
    expect(branches).toHaveLength(4);
    expect((screen.getByRole("radio", { name: /B1 突破回踩/ }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole("radio", { name: /trail 跟踪止损/ }) as HTMLInputElement).checked).toBe(true);
    expect(screen.getAllByRole("radio", { name: /fixed 固定前高止盈/ })).toHaveLength(1);
  });
});
