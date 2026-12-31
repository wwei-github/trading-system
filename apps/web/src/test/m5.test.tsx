import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import {
  ADMISSION_REASON_LABEL,
  CAPABILITY_LABEL,
  CONNECTION_STATUS_LABEL,
  admissionSummary,
  authorizationState,
  connectionStatusTone,
  verificationEvidence,
  type LiveConnection,
  LiveStatusBanner,
  type LiveStatus,
} from "@/features/LivePanels";

function makeConnection(overrides: Partial<LiveConnection> = {}): LiveConnection {
  const now = new Date("2026-06-01T00:00:00Z");
  return {
    id: "conn_1",
    connection_ref: "live/cn/acc_1",
    market: "cn",
    environment: "LIVE",
    venue: "SSE",
    product: "EQUITY",
    account_id: "acc_1",
    name: "受控通道",
    status: "READ_ONLY_VERIFIED",
    approved: true,
    approved_market: "cn",
    approved_product: "EQUITY",
    approved_account: "venue-acc_1",
    approved_by: "usr_admin",
    approved_at: "2026-05-01T00:00:00Z",
    authorized_from: "2026-05-01T00:00:00Z",
    authorized_until: "2026-07-01T00:00:00Z",
    data_authorized: true,
    data_authorized_until: "2026-07-01T00:00:00Z",
    compliance: { program_trading_reported: true },
    credential: { ref: "live/cn/acc_1", scope: "read_only", fingerprint: "abc123", account_ref: "venue-acc_1", withdrawal_enabled: false },
    capabilities: ["balances", "open_orders", "fills"],
    verification: {
      at: "2026-05-02T00:00:00Z",
      evidence: { balances: { cash: "1000000", currency: "CNY" }, open_orders_count: 2, fills_count: 5, reconciliation_status: "MATCHED" },
    },
    acceptance: {},
    rejection_reasons: [],
    last_verified_at: "2026-05-02T00:00:00Z",
    last_verified_by: "usr_admin",
    connected: true,
    last_heartbeat_at: "2026-06-01T00:00:00Z",
    writer_deployment_id: null,
    writer_lease_until: null,
    writer_generation: 0,
    version: 1,
    read_only: true,
    trade_enabled: false,
    ...overrides,
  };
}

describe("M5 helpers", () => {
  it("maps connection status to tones and labels", () => {
    expect(CONNECTION_STATUS_LABEL.READ_ONLY_VERIFIED).toBe("只读已核验");
    expect(CONNECTION_STATUS_LABEL.TRADE_VERIFIED).toBe("交易已核验");
    expect(connectionStatusTone("TRADE_VERIFIED")).toBe("success");
    expect(connectionStatusTone("READ_ONLY_VERIFIED")).toBe("outline");
    expect(connectionStatusTone("REJECTED")).toBe("destructive");
    expect(connectionStatusTone("CLOSED")).toBe("warning");
  });

  it("translates admission rejection reasons and keeps unknown codes", () => {
    const summary = admissionSummary([
      { code: "NOT_APPROVED" },
      { code: "ACCEPTANCE_FAILED" },
      { code: "SOME_NEW_CODE", message: "新原因" },
    ]);
    expect(summary).toEqual(["通道未获审批", "通道验收未通过", "新原因"]);
    expect(admissionSummary(undefined)).toEqual([]);
    expect(ADMISSION_REASON_LABEL.LIVE_DISABLED).toBe("实盘能力默认关闭");
    expect(CAPABILITY_LABEL.submit_order).toBe("送单");
  });

  it("checks authorization validity against current time", () => {
    const now = new Date("2026-06-01T00:00:00Z").getTime();
    const conn = makeConnection();
    expect(authorizationState(conn, now)).toEqual({ valid: true, text: "授权有效" });
    expect(authorizationState({ ...conn, authorized_until: "2026-05-01T00:00:00Z" }, now)).toEqual({ valid: false, text: "授权已过期" });
    expect(authorizationState({ ...conn, authorized_until: null }, now)).toEqual({ valid: false, text: "未登记授权有效期" });
    expect(authorizationState({ ...conn, authorized_from: "2026-07-01T00:00:00Z" }, now)).toEqual({ valid: false, text: "授权尚未生效" });
    expect(authorizationState({ ...conn, data_authorized: false }, now)).toEqual({ valid: false, text: "数据授权未确认" });
    expect(authorizationState({ ...conn, data_authorized_until: "2026-05-01T00:00:00Z" }, now)).toEqual({ valid: false, text: "数据授权已过期" });
  });

  it("summarizes read-only verification evidence", () => {
    const ev = verificationEvidence(makeConnection());
    expect(ev).toEqual({ balances: "1000000", openOrders: 2, fills: 5, reconciliation: "MATCHED" });
    expect(verificationEvidence(makeConnection({ verification: {} }))).toEqual({ balances: null, openOrders: null, fills: null, reconciliation: null });
  });

  it("renders live status banner with continuous state and rejection reasons", () => {
    const status: LiveStatus = {
      account_id: "acc_1",
      environment: "LIVE",
      paused: false,
      pause_reason: null,
      limits_version: 3,
      connection: makeConnection(),
      admission: { allowed: false, reasons: [{ code: "CONNECTION_LOST" }, { code: "READ_ONLY_CONNECTION" }] },
      heartbeat_fresh: false,
    };
    render(<LiveStatusBanner status={status} accountName="实盘一号" timezone="Asia/Shanghai" strategyVersions={{ A: "sv_aaaaaa111111" }} />);
    expect(screen.getByText("实盘环境")).toBeInTheDocument();
    expect(screen.getByText("账户 实盘一号")).toBeInTheDocument();
    expect(screen.getByText("限额版本 v3")).toBeInTheDocument();
    expect(screen.getByText("准入未通过")).toBeInTheDocument();
    expect(screen.getByText("执行器失联")).toBeInTheDocument();
    expect(screen.getByText(/拒绝原因：执行连接失联或心跳超时；只读连接无法交易/)).toBeInTheDocument();
    // 准入拒绝原因可读
    expect(admissionSummary(status.admission.reasons)).toEqual(["执行连接失联或心跳超时", "只读连接无法交易"]);
  });
});
