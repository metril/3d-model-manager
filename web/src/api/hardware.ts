/** The shared hardware catalogue. */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, ApiError } from "@/api/client";
import type {
  HardwareCadPatch,
  HardwareCategory,
  HardwareKindCount,
  HardwareOut,
  HardwarePage,
  HardwareSource,
  HardwareSourceIn,
  HardwareSpec,
} from "@/api/types";

export interface HardwareEntryIn {
  spec: HardwareSpec;
  brand?: string | null;
  part_number?: string | null;
  hole_mm?: number | null;
  notes?: string | null;
}

export interface HardwareResult {
  index: number;
  status: "added" | "exists" | "invalid";
  item: HardwareOut | null;
  error: string | null;
}

/** A custom entry's own kind, or a built-in category. */
export interface KindFilterValue {
  category: HardwareCategory;
  kind?: string | null;
}

/** The catalogue by cursor, common sizes first; `q` may name a part not held yet. */
function useHardwarePages(key: string, q: string, filter: KindFilterValue | undefined, size: number, enabled: boolean) {
  return useInfiniteQuery({
    queryKey: ["hardware", key, q, filter?.category ?? null, filter?.kind ?? null],
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({
        q,
        page_size: String(size),
        ...(filter && { category: filter.category }),
        ...(filter?.kind && { kind: filter.kind }),
        ...(pageParam && { cursor: pageParam }),
      });
      return api.get<HardwarePage>(`/hardware?${params}`, { signal });
    },
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled,
    placeholderData: keepPreviousData,
  });
}

export const useHardwareSearch = (q: string, enabled: boolean, filter?: KindFilterValue) =>
  useHardwarePages("search", q, filter, 30, enabled);

export const useCatalogue = (q: string, filter: KindFilterValue | undefined) =>
  useHardwarePages("catalogue", q, filter, 100, true);

/** Every kind held, with how many. */
export function useHardwareKinds(enabled = true) {
  return useQuery({
    queryKey: ["hardware", "kinds"],
    queryFn: ({ signal }) => api.get<HardwareKindCount[]>("/hardware/kinds", { signal }),
    enabled,
  });
}

export function useAddHardware() {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { silentError: true },
    mutationFn: async (entry: HardwareEntryIn) => {
      const { results } = await api.post<{ results: HardwareResult[] }>("/hardware", { items: [entry] });
      return results[0];
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["hardware"] }),
  });
}

/** One file as the raw body, with progress; answers with the entry. */
export function putHardwareFile(
  hardwareId: number,
  file: File,
  sourceId: number | null,
  onProgress?: (fraction: number) => void,
): Promise<HardwareOut> {
  const params = new URLSearchParams({ name: file.name, ...(sourceId !== null && { source_id: String(sourceId) }) });
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", `/api/hardware/${hardwareId}/files?${params}`);
    xhr.withCredentials = true;
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress?.(e.loaded / e.total);
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        // Not JSON: a proxy's own page.
      }
      if (xhr.status >= 200 && xhr.status < 300) return resolve(body as HardwareOut);
      const detail = (body as { detail?: unknown } | null)?.detail;
      reject(new ApiError(xhr.status, typeof detail === "string" ? detail : `HTTP ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error("network error"));
    xhr.send(file);
  });
}

/** Changes of the catalogue show in searches, guides and stock. */
function useCatalogueMutation<V, R>(fn: (v: V) => Promise<R>) {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { silentError: true },
    mutationFn: fn,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["hardware"] });
      void queryClient.invalidateQueries({ queryKey: ["hardware-stock"] });
    },
  });
}

export const useUpdateHardware = () =>
  useCatalogueMutation(({ id, ...body }: { id: number; spec?: HardwareSpec; notes?: string | null }) =>
    api.patch<HardwareOut>(`/hardware/${id}`, body),
  );

export const useDeleteHardware = () => useCatalogueMutation((id: number) => api.delete<void>(`/hardware/${id}`));

export const useSaveSource = (hardwareId: number) =>
  useCatalogueMutation(({ id, ...body }: HardwareSourceIn & { id?: number }) =>
    id
      ? api.patch<HardwareSource>(`/hardware/${hardwareId}/sources/${id}`, body)
      : api.post<HardwareSource>(`/hardware/${hardwareId}/sources`, body),
  );

export const useDeleteSource = (hardwareId: number) =>
  useCatalogueMutation((id: number) => api.delete<void>(`/hardware/${hardwareId}/sources/${id}`));

/** One entry, for its makers. */
export function useHardwareEntry(id: number | null) {
  return useQuery({
    queryKey: ["hardware", "entry", id],
    queryFn: ({ signal }) => api.get<HardwareOut>(`/hardware/${id}`, { signal }),
    enabled: id !== null,
  });
}

export const useDeleteFile = (hardwareId: number) =>
  useCatalogueMutation((fileId: number) => api.delete<HardwareOut>(`/hardware/${hardwareId}/files/${fileId}`));

/** Which file is drawn, or how it sits. */
export const usePatchCad = (hardwareId: number) =>
  useCatalogueMutation((body: HardwareCadPatch) => api.patch<HardwareOut>(`/hardware/${hardwareId}/cad`, body));
