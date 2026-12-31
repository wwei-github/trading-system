import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest, setCsrfToken, type Market } from "@/api/client";

export interface SessionUser {
  id: string;
  username: string;
  display_name: string;
  role: string;
  markets: Market[];
  account_ids: string[];
  permissions: string[];
}

export interface SessionInfo {
  user: SessionUser;
  csrf_token: string;
  expires_at: string;
}

export const SESSION_KEY = ["session"] as const;

export function useSession() {
  return useQuery<SessionInfo | null>({
    queryKey: SESSION_KEY,
    queryFn: async () => {
      try {
        const data = await apiRequest<SessionInfo>("/api/v1/session");
        setCsrfToken(data.csrf_token);
        return data;
      } catch {
        setCsrfToken(null);
        return null;
      }
    },
    retry: false,
    staleTime: 60_000,
  });
}

export function useLogin() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: { username: string; password: string }) =>
      apiRequest<SessionInfo>("/api/v1/session", { method: "POST", body: payload }),
    onSuccess: (data) => {
      setCsrfToken(data.csrf_token);
      qc.setQueryData(SESSION_KEY, data);
    },
  });
}

export function useLogout() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiRequest<{ status: string }>("/api/v1/session", { method: "DELETE" }),
    onSuccess: () => {
      setCsrfToken(null);
      qc.clear();
    },
  });
}

export function can(user: SessionUser | undefined | null, permission: string) {
  return !!user && user.permissions.includes(permission);
}

export const AuthContext = React.createContext<{ session: SessionInfo | null; user: SessionUser | null }>({
  session: null,
  user: null,
});

export function useAuth() {
  return React.useContext(AuthContext);
}
