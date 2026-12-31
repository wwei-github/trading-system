import * as React from "react";
import { useNavigate } from "react-router-dom";
import { useLogin } from "./auth";
import { Button } from "@/components/ui/button";
import { Alert, Field, Input } from "@/components/ui/primitives";
import { ApiError } from "@/api/client";

export function LoginPage() {
  const login = useLogin();
  const navigate = useNavigate();
  const [username, setUsername] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [error, setError] = React.useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const session = await login.mutateAsync({ username, password });
      const target = session.user.markets.includes("cn") ? "/cn/overview" : `/${session.user.markets[0] ?? "cn"}/overview`;
      navigate(target, { replace: true });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "登录失败");
    }
  };

  return (
    <div className="flex h-full items-center justify-center p-4">
      <form onSubmit={submit} className="w-full max-w-sm rounded-lg border border-[var(--border)] bg-[var(--card)] p-6 shadow-sm">
        <h1 className="text-base font-semibold">登录交易系统</h1>
        <p className="mt-1 text-xs text-[var(--muted-fg)]">登录一次，在 A 股与虚拟币专区之间切换。</p>
        <div className="mt-4 flex flex-col gap-3">
          <Field label="用户名">
            <Input name="username" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
          </Field>
          <Field label="密码">
            <Input name="password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
          </Field>
          {error && <Alert tone="destructive">{error}</Alert>}
          <Button type="submit" disabled={login.isPending}>
            {login.isPending ? "登录中…" : "登录"}
          </Button>
        </div>
      </form>
    </div>
  );
}
