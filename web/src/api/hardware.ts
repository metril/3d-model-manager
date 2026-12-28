/** The shared hardware catalogue. */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { HardwareCategory, HardwareOut, HardwareSource, HardwareSourceIn, HardwareSpec } from "@/api/types";

export interface HardwareEntryIn {
  spec: HardwareSpec;
  brand?: string | null;
  part_number?: string | null;
  hole_mm?: number | null;
  notes?: string | null;
}

export interface HardwareResult {
  index: number;
  status: "added" | "exists" | "invalid" | "limited";
  item: HardwareOut | null;
  error: string | null;
}

export function useHardwareSearch(q: string, enabled: boolean, category?: HardwareCategory) {
  const params = new URLSearchParams({ q, page_size: "30", ...(category && { category }) });
  return useQuery({
    queryKey: ["hardware", q, category ?? null],
    queryFn: ({ signal }) => api.get<{ items: HardwareOut[]; total: number }>(`/hardware?${params}`, { signal }),
    enabled,
    placeholderData: keepPreviousData,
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

const CATALOGUE_PAGE = 100;

/** The whole catalogue, a page at a time. */
export function useCatalogue(q: string, category: HardwareCategory | undefined) {
  return useInfiniteQuery({
    queryKey: ["hardware", "catalogue", q, category ?? null],
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ q, page: String(pageParam), page_size: String(CATALOGUE_PAGE), ...(category && { category }) });
      return api.get<{ items: HardwareOut[]; total: number }>(`/hardware?${params}`, { signal });
    },
    initialPageParam: 1,
    getNextPageParam: (last, pages) => (pages.length * CATALOGUE_PAGE < last.total ? pages.length + 1 : undefined),
    placeholderData: keepPreviousData,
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
