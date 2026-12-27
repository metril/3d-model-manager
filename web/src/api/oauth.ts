/** OAuth sign-in for the built-in MCP server: the consent request and the connected tools. */
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";

export type OAuthScope = "library" | "profiles" | "inventory" | "slice" | "files";

export interface ConsentArea {
  scope: OAuthScope;
  requested: boolean;
  allowed: boolean;
  required: boolean;
}

export interface ConsentRequest {
  id: string;
  client_host: string;
  /** Chosen by the tool: show only through `cleanName`. */
  client_name: string;
  redirect_host: string;
  loopback: boolean;
  expires_at: string;
  user: { username: string };
  nonce: string;
  areas: ConsentArea[];
}

export interface Connection {
  id: number;
  client_host: string;
  client_name: string;
  scopes: OAuthScope[];
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  /** Admins only, else null. */
  username: string | null;
  mine: boolean;
}

export function useConsentRequest(id: string, enabled: boolean) {
  return useQuery({
    queryKey: ["oauth", "request", id] as const,
    queryFn: () => api.get<ConsentRequest>(`/oauth/requests/${encodeURIComponent(id)}`),
    enabled,
    // The nonce and the switches must not change under the person's hands.
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
  });
}

export function useConsentDecision(id: string) {
  return useMutation({
    meta: { silentError: true },
    mutationFn: (body: { allow: boolean; nonce: string; scopes: OAuthScope[] }) =>
      api.post<{ redirect_to: string }>(`/oauth/requests/${encodeURIComponent(id)}/decision`, body),
  });
}

export const connectionsQueryOptions = queryOptions({
  queryKey: ["settings", "connections"] as const,
  queryFn: () => api.get<Connection[]>("/settings/connections"),
});

export function useConnections() {
  return useQuery(connectionsQueryOptions);
}

export function useRemoveConnection() {
  const qc = useQueryClient();
  return useMutation({
    meta: { silentError: true }, // the row shows the error
    mutationFn: (id: number) => api.delete<void>(`/settings/connections/${id}`),
    onSettled: () => qc.invalidateQueries({ queryKey: connectionsQueryOptions.queryKey }),
  });
}
