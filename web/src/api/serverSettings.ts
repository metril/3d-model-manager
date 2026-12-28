/** Admin "Server" settings (env -> UI): config, slicer test, live status. */
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import { featuresQueryOptions } from "@/api/features";

export type LogLevel = "DEBUG" | "INFO" | "WARNING" | "ERROR";

export type SmtpSecurity = "none" | "starttls" | "tls";

export interface SmtpConfig {
  host: string;
  port: number;
  security: SmtpSecurity;
  username: string;
  /** Always "***" when set; sending "***" back keeps it, ""/null clears. */
  password: string | null;
  from_addr: string;
  from_name: string;
}

export interface ServerConfig {
  smtp: SmtpConfig;
  public_url: string | null;
  max_upload_bytes: number;
  max_download_bytes: number;
  sse_heartbeat_s: number;
  log_level: LogLevel;
  /** Index of hardware packs (https); "" is off. */
  hardware_library_url: string;
  slicer_enabled: boolean;
  slicer_url: string;
  slice_timeout_s: number;
  orcaslicer_enabled: boolean;
  /** Offer the printers to OrcaSlicer (effective only while it is enabled). */
  orcaslicer_share_printers: boolean;
  orcaslicer_url: string;
  orcaslicer_launcher_url: string;
  /** Always "***" when set; sending "***" back keeps it, ""/null clears. */
  orcaslicer_launcher_token: string | null;
  vp_bind: string;
  vp_port_ssdp: number;
  vp_port_mqtt: number;
  vp_port_ftp: number;
  vp_pasv_min: number;
  vp_pasv_max: number;
  vp_pasv_address: string | null;
  /** Let AI tools connect to `/mcp` by signing in. */
  mcp_oauth_enabled: boolean;
}

export type McpOAuthStatus = "ready" | "off" | "needs_https_public_url" | "public_url_has_path" | "local_only";

export interface ServerSettingsOut {
  config: ServerConfig;
  seeded_from_env: Record<string, string>;
  ignored_env: string[];
  derived: { cookie_secure: boolean | null; request_origin: string };
  mcp_oauth_status: McpOAuthStatus;
}

export interface SlicerTestOut {
  ok: boolean;
  latency_ms: number | null;
  detail: string;
}

export type VpState = "idle" | "running" | "error" | "offline";

export interface SlicerProbeInfo {
  version?: string;
  slicer_version?: string;
  busy?: boolean;
  running?: number;
  max_concurrency?: number;
  job_timeout_s?: number;
  mem_limit?: number;
}

export interface ServerStatusOut {
  slicer: { ok: boolean; detail: string; info?: SlicerProbeInfo | null };
  slicer_healthy: boolean | null;
  obico: { ok: boolean; detail: string };
  virtual_printer: {
    state: VpState;
    vp_id: number | null;
    bind: string | null;
    ports: { ssdp: number; mqtt: number; ftp: number } | null;
    pasv: number[] | null;
    errors: string[];
    ts: string | null;
  };
}

export const serverSettingsQueryOptions = queryOptions({
  queryKey: ["settings", "server"] as const,
  queryFn: () => api.get<ServerSettingsOut>("/settings/server"),
});

export const serverStatusQueryOptions = queryOptions({
  queryKey: ["settings", "server", "status"] as const,
  queryFn: () => api.get<ServerStatusOut>("/settings/server/status"),
  refetchInterval: 15_000,
});

export function useServerSettings() {
  return useQuery(serverSettingsQueryOptions);
}

export function useServerStatus() {
  return useQuery(serverStatusQueryOptions);
}

/** Takes a PATCH of this card's fields and merges it onto the latest cached config, so
 * saves from different cards don't clobber each other; `scope` serialises the PUTs. */
export function useUpdateServerSettings() {
  const qc = useQueryClient();
  return useMutation({
    scope: { id: "server-settings" },
    // Every card reports its own save error.
    meta: { silentError: true },
    mutationFn: (patch: Partial<ServerConfig>) => {
      const current = qc.getQueryData(serverSettingsQueryOptions.queryKey);
      if (!current) throw new Error("Server settings not loaded");
      return api.put<ServerSettingsOut>("/settings/server", { ...current.config, ...patch });
    },
    onSuccess: (data) => {
      qc.setQueryData(serverSettingsQueryOptions.queryKey, data);
      void qc.invalidateQueries({ queryKey: serverStatusQueryOptions.queryKey });
      void qc.invalidateQueries({ queryKey: featuresQueryOptions.queryKey });
    },
  });
}

export function useTestSlicer() {
  return useMutation({
    mutationFn: (url?: string) =>
      api.post<SlicerTestOut>("/settings/server/slicer/test", url ? { url } : {}),
  });
}

export interface SmtpTestOut {
  ok: boolean;
  error: string | null;
}

/** Sends a test mail synchronously via the SAVED server SMTP. */
export function useSmtpTest() {
  return useMutation({
    mutationFn: (to: string) => api.post<SmtpTestOut>("/settings/server/smtp/test", { to }),
  });
}
