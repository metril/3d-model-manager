/** OrcaSlicer sidecar: open a file in the streamed GUI, track the active session. */
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { useAuth } from "@/api/auth";
import { api } from "@/api/client";
import { useFeatures } from "@/api/features";
import type { FileOut } from "@/api/types";

export interface OrcaSlicerSessionFile {
  id: number;
  name: string;
}

export interface OrcaSlicerSession {
  token: string;
  model_slug: string;
  model_id: number;
  revision_id: number;
  files: OrcaSlicerSessionFile[];
  /** The printer whose filaments OrcaSlicer opened with (null = none). */
  printer_id?: number | null;
  created_at: string;
  expires_at: string;
  orcaslicer_running: boolean;
  /** Latest filament preload; "skipped" = the printer/filament presets could not be resolved. */
  preload?: { status: "applied" | "skipped" | "failed" | "none"; at: number | null; mode: string | null } | null;
  /** The printer connection changed; OrcaSlicer must be restarted to pick it up. */
  proxy_pending_restart?: boolean;
}

export interface OpenInOrcaSlicerOut {
  token: string;
  iframe_path: string;
  replaced_session: boolean;
  files: OrcaSlicerSessionFile[];
  /** Script/print-host settings left out of the session's copies (key names). */
  removed_settings?: string[];
}

/** An enabled printer the user can see, with the colours loaded in it. */
export interface OrcaSlicerPrinter {
  id: number;
  name: string;
  model: string | null;
  colors: string[];
  /** OrcaSlicer is connected to this printer right now. */
  connected?: boolean;
}

export interface AddToOrcaSlicerOut {
  mode: "handoff" | "import";
  file: OrcaSlicerSessionFile;
  /** Filament preload outcome of this add; filaments apply on the next OrcaSlicer launch. */
  preload?: "applied" | "skipped" | "failed" | null;
  removed_settings?: string[];
}

/** Formats OrcaSlicer can open (the backend answers 400 for anything else). */
export const ORCASLICER_FORMATS = ["3mf", "stl", "obj", "step", "stp"] as const;

export function isOrcaSlicerOpenable(file: Pick<FileOut, "format">): boolean {
  return (ORCASLICER_FORMATS as readonly string[]).includes(file.format);
}

export const orcaslicerSessionQueryOptions = queryOptions({
  queryKey: ["orcaslicer", "session"] as const,
  // 204 (no session) resolves to undefined; normalise to null (react-query forbids undefined).
  queryFn: async () => (await api.get<OrcaSlicerSession | undefined>("/orcaslicer/session")) ?? null,
});

/** OrcaSlicer is configured and switched on (Settings -> Server) AND the user is an admin
 * (the proxy and session routes are admin-only, so members would see dead entries). */
export function useOrcaSlicerEnabled(): boolean {
  const configured = !!useFeatures().data?.orcaslicer_configured;
  const isAdmin = useAuth().data?.role === "admin";
  return configured && isAdmin;
}

export function useOrcaSlicerSession(opts: { enabled?: boolean } = {}) {
  return useQuery({
    ...orcaslicerSessionQueryOptions,
    enabled: opts.enabled ?? true,
  });
}

export const orcaslicerPrintersQueryOptions = queryOptions({
  queryKey: ["orcaslicer", "printers"] as const,
  queryFn: async () => (await api.get<OrcaSlicerPrinter[] | undefined>("/orcaslicer/printers")) ?? [],
  staleTime: 30_000,
});

export function useOrcaSlicerPrinters(opts: { enabled?: boolean } = {}) {
  return useQuery({ ...orcaslicerPrintersQueryOptions, enabled: opts.enabled ?? true });
}

export type PluginState = "installed" | "installing" | "missing" | "error";

export interface OrcaSlicerConnection {
  enabled: boolean;
  proxy_running: boolean;
  error: string | null;
  plugin: {
    state: PluginState;
    name: string;
    release: string;
    source: string;
    license: string;
    version: string | null;
    error: string | null;
  };
}

export const orcaslicerConnectionQueryOptions = queryOptions({
  queryKey: ["orcaslicer", "connection"] as const,
  queryFn: () => api.get<OrcaSlicerConnection>("/orcaslicer/connection"),
});

export function useOrcaSlicerConnection(opts: { enabled?: boolean } = {}) {
  return useQuery({ ...orcaslicerConnectionQueryOptions, enabled: opts.enabled ?? true });
}

export function useReinstallPlugin() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<void>("/orcaslicer/plugin/reinstall", {}),
    onSuccess: () => qc.invalidateQueries({ queryKey: orcaslicerConnectionQueryOptions.queryKey }),
  });
}

export function useOpenFilesInOrcaSlicer(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silentError: true },
    mutationFn: ({ fileIds, printerId }: { fileIds: number[]; printerId?: number | null }) =>
      api.post<OpenInOrcaSlicerOut>(`/models/${slug}/orcaslicer`, { file_ids: fileIds, ...(printerId ? { printer_id: printerId } : {}) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: orcaslicerSessionQueryOptions.queryKey }),
  });
}

export function useAddToOrcaSlicer(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silentError: true },
    mutationFn: (fileId: number) => api.post<AddToOrcaSlicerOut>(`/models/${slug}/files/${fileId}/orcaslicer/add`, {}),
    onSuccess: () => qc.invalidateQueries({ queryKey: orcaslicerSessionQueryOptions.queryKey }),
  });
}

/** True when an active session belongs to this model and doesn't hold the file yet. */
export function canAddToSession(session: OrcaSlicerSession | null | undefined, slug: string, fileId: number): boolean {
  return !!session && session.model_slug === slug && !session.files.some((f) => f.id === fileId);
}

export function useEndOrcaSlicerSession() {
  const qc = useQueryClient();
  return useMutation({
    meta: { silentError: true },
    mutationFn: () => api.delete<void>("/orcaslicer/session"),
    onSuccess: () => qc.invalidateQueries({ queryKey: orcaslicerSessionQueryOptions.queryKey }),
  });
}

/** One of the user's own OrcaSlicer filament presets (`filament_id` = a spool's tray_info_idx). */
export interface OrcaUserFilament {
  name: string;
  filament_id: string;
  filament_type: string | null;
  colour: string | null;
  nozzle_min: number | null;
  nozzle_max: number | null;
}

/** The user's OrcaSlicer filament presets; empty when the slicer is off or unreachable. */
export function useOrcaUserFilaments() {
  const configured = !!useFeatures().data?.orcaslicer_configured;
  return useQuery({
    queryKey: ["orcaslicer", "filaments"] as const,
    queryFn: async () =>
      (await api.get<{ online: boolean; filaments: OrcaUserFilament[] }>("/orcaslicer/filaments"))?.filaments ?? [],
    enabled: configured,
    staleTime: 60_000,
  });
}
