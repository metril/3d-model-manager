/** Hardware pack imports: the file goes up, the worker reads and applies it, and
 * `hardware_import.updated` says when to look again (`useEvents`). */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, ApiError } from "@/api/client";
import type {
  HardwareImport,
  HardwareImportRowPage,
  HardwareImportRowStatus,
  HardwareImportSelect,
  HardwareLibrary,
  HardwareMapping,
  HardwareSavedMapping,
} from "@/api/types";

export const ALL = ["hardware-imports"] as const;
export const LIST = [...ALL, "list"] as const;
export const one = (id: number) => [...ALL, "one", id] as const;
export const rowsKey = (id: number) => ["hardware-import-rows", id] as const;

/** The worker has something to do. */
export const RUNNING = new Set(["reading", "applying", "undoing"]);

export const useImports = () =>
  useQuery({ queryKey: LIST, queryFn: ({ signal }) => api.get<HardwareImport[]>("/hardware/imports", { signal }) });

export const useImport = (id: number | null) =>
  useQuery({
    queryKey: one(id ?? 0),
    queryFn: ({ signal }) => api.get<HardwareImport>(`/hardware/imports/${id}`, { signal }),
    enabled: id !== null,
  });

export interface RowFilter {
  status?: HardwareImportRowStatus;
  kind?: string;
  q?: string;
  /** Only rows an undo left something of. */
  kept?: boolean;
}

export function rowsPage(id: number, filter: RowFilter, cursor: number, limit: number, signal?: AbortSignal) {
  const params = new URLSearchParams({
    limit: String(limit),
    cursor: String(cursor),
    ...(filter.status && { status: filter.status }),
    ...(filter.kind && { kind: filter.kind }),
    ...(filter.q && { q: filter.q }),
    ...(filter.kept && { kept: "true" }),
  });
  return api.get<HardwareImportRowPage>(`/hardware/imports/${id}/entries?${params}`, { signal });
}

export const useImportRows = (id: number, filter: RowFilter) =>
  useInfiniteQuery({
    queryKey: [...rowsKey(id), filter.status ?? null, filter.kind ?? null, filter.q ?? null, filter.kept ?? false],
    queryFn: ({ pageParam, signal }) => rowsPage(id, filter, pageParam, 200, signal),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });

/** How many rows a choice would change: the same question `apply` answers, writing nothing. */
// Keyed by where the import stands, not under the rows: those are invalidated
// the moment it starts to apply, when this question is refused.
export const useImportChanges = (row: Pick<HardwareImport, "id" | "state" | "done">, body: HardwareImportSelect, enabled: boolean) =>
  useQuery({
    queryKey: ["hardware-import-changes", row.id, row.state, row.done, body],
    queryFn: () => api.post<HardwareImport>(`/hardware/imports/${row.id}/apply`, { ...body, dry_run: true }),
    enabled,
    placeholderData: keepPreviousData,
  });

/** The file as the raw body, with progress. */
export function uploadImport(file: Blob, name: string, onProgress?: (fraction: number) => void): Promise<HardwareImport> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/hardware/imports?${new URLSearchParams({ filename: name })}`);
    xhr.withCredentials = true;
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress?.(e.loaded / e.total);
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        // Not JSON: a proxy's own page.
      }
      if (xhr.status >= 200 && xhr.status < 300) return resolve(body as HardwareImport);
      const detail = (body as { detail?: unknown } | null)?.detail;
      reject(new ApiError(xhr.status, typeof detail === "string" ? detail : `HTTP ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error("network error"));
    xhr.send(file);
  });
}

/** A change to imports: the answer is the import as it now is. */
function useImportMutation<V>(fn: (v: V) => Promise<HardwareImport>) {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { silentError: true },
    mutationFn: fn,
    onSuccess: (row) => {
      queryClient.setQueryData(one(row.id), row);
      // The worker may have moved on, and said so, before this answer came.
      void queryClient.invalidateQueries({ queryKey: one(row.id) });
      void queryClient.invalidateQueries({ queryKey: LIST });
      void queryClient.invalidateQueries({ queryKey: rowsKey(row.id) });
    },
  });
}

export const useUpload = () =>
  useImportMutation(({ file, name, onProgress }: { file: Blob; name: string; onProgress?: (f: number) => void }) =>
    uploadImport(file, name, onProgress),
  );
export const useFromLibrary = () =>
  useImportMutation((pack: string) => api.post<HardwareImport>("/hardware/imports/from-library", { pack }));
export const useApplyImport = (id: number) =>
  useImportMutation((body: HardwareImportSelect) => api.post<HardwareImport>(`/hardware/imports/${id}/apply`, body));
export const useSetMapping = (id: number) =>
  useImportMutation((body: HardwareMapping) => api.put<HardwareImport>(`/hardware/imports/${id}/mapping`, body));
export const useImportAction = (id: number) =>
  useImportMutation((action: "cancel" | "resume" | "undo") => api.post<HardwareImport>(`/hardware/imports/${id}/${action}`));

export function useDeleteImport() {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { silentError: true },
    mutationFn: (id: number) => api.delete<void>(`/hardware/imports/${id}`),
    onSuccess: (_, id) => {
      queryClient.removeQueries({ queryKey: one(id) });
      void queryClient.invalidateQueries({ queryKey: LIST });
    },
  });
}

export const useMappings = () =>
  useQuery({
    queryKey: ["hardware-mappings"],
    queryFn: ({ signal }) => api.get<HardwareSavedMapping[]>("/hardware/mappings", { signal }),
  });

export function useSaveMapping() {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { silentError: true },
    mutationFn: (body: { name: string; mapping: HardwareMapping }) => api.put<HardwareSavedMapping>("/hardware/mappings", body),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["hardware-mappings"] }),
  });
}

export function useDeleteMapping() {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { silentError: true },
    mutationFn: (id: number) => api.delete<void>(`/hardware/mappings/${id}`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["hardware-mappings"] }),
  });
}

export interface PackKind {
  id: string;
  title: string;
  fields: { name: string; title?: string; options?: (string | { value: string; label?: string })[] }[];
}

export const usePackKinds = () =>
  useQuery({
    queryKey: ["hardware-pack-kinds"],
    queryFn: ({ signal }) => api.get<PackKind[]>("/hardware/pack-kinds", { signal }),
    staleTime: Infinity,
  });

export function usePacks() {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["hardware-packs"],
    queryFn: ({ signal }) => api.get<HardwareLibrary>("/hardware/packs", { signal }),
    retry: false,
  });
  const again = useMutation({
    meta: { silentError: true },
    mutationFn: () => api.get<HardwareLibrary>("/hardware/packs?refresh=true"),
    onSuccess: (data) => queryClient.setQueryData(["hardware-packs"], data),
  });
  return { query, again };
}
