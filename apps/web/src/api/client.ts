/** 类型化 API 客户端：统一错误体、CSRF、市场前缀与幂等键。 */
export type Market = "cn" | "crypto";
export type Environment = "BACKTEST" | "PAPER" | "LIVE";

export interface ApiErrorBody {
  code: string;
  message: string;
  request_id: string;
  details?: Record<string, unknown>;
}

export class ApiError extends Error {
  status: number;
  code: string;
  requestId: string;
  details: Record<string, unknown>;
  constructor(status: number, body: ApiErrorBody) {
    super(body.message || body.code);
    this.status = status;
    this.code = body.code;
    this.requestId = body.request_id;
    this.details = body.details ?? {};
  }
}

let csrfToken: string | null = null;
export function setCsrfToken(token: string | null) {
  csrfToken = token;
}

export interface RequestOptions {
  method?: string;
  body?: unknown;
  headers?: Record<string, string>;
  market?: Market;
  environment?: Environment;
  accountId?: string | null;
  idempotencyKey?: string;
  raw?: boolean;
  signal?: AbortSignal;
}

export function marketPrefix(market: Market) {
  return `/api/v1/markets/${market}`;
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, headers = {}, environment, accountId, idempotencyKey, signal } = options;
  const finalHeaders: Record<string, string> = { ...headers };
  if (body !== undefined && !(body instanceof FormData)) {
    finalHeaders["Content-Type"] = "application/json";
  }
  if (environment) finalHeaders["X-Environment"] = environment;
  if (accountId) finalHeaders["X-Account-Id"] = accountId;
  if (idempotencyKey) finalHeaders["Idempotency-Key"] = idempotencyKey;
  if (method !== "GET" && csrfToken) finalHeaders["X-CSRF-Token"] = csrfToken;

  const response = await fetch(path, {
    method,
    headers: finalHeaders,
    credentials: "include",
    body: body === undefined ? undefined : body instanceof FormData ? body : JSON.stringify(body),
    signal,
  });

  const contentType = response.headers.get("content-type") || "";
  if (!response.ok) {
    let parsed: ApiErrorBody = { code: "HTTP_ERROR", message: response.statusText, request_id: "" };
    if (contentType.includes("application/json")) {
      try {
        parsed = await response.json();
      } catch {
        /* ignore */
      }
    }
    throw new ApiError(response.status, parsed);
  }
  if (contentType.includes("application/json")) {
    return (await response.json()) as T;
  }
  return (await response.text()) as unknown as T;
}

export async function downloadFile(path: string, options: RequestOptions = {}) {
  const { headers = {}, environment, accountId } = options;
  const finalHeaders: Record<string, string> = { ...headers };
  if (environment) finalHeaders["X-Environment"] = environment;
  if (accountId) finalHeaders["X-Account-Id"] = accountId;
  const response = await fetch(path, { headers: finalHeaders, credentials: "include" });
  if (!response.ok) {
    let parsed: ApiErrorBody = { code: "HTTP_ERROR", message: response.statusText, request_id: "" };
    try {
      parsed = await response.json();
    } catch {
      /* ignore */
    }
    throw new ApiError(response.status, parsed);
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "download";
  a.click();
  URL.revokeObjectURL(url);
}

export function newIdempotencyKey() {
  return typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`;
}
