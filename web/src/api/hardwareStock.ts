/** What people have of the catalogue's parts. */
import { keepPreviousData, useInfiniteQuery, useMutation, useQueryClient, type InfiniteData } from "@tanstack/react-query";

import { api } from "@/api/client";
import type {
  HardwareCategory,
  HardwareStockEntryIn,
  HardwareStockOut,
  HardwareStockPage,
  HardwareStockPatchIn,
  HardwareStockSaveOut,
} from "@/api/types";
import { downloadBlob, fetchBlob } from "@/api/spoolAdmin";

export interface StockFilters {
  owner: "me" | "all";
  q: string;
  category?: HardwareCategory;
  locationId?: number;
}

export function useHardwareStock({ owner, q, category, locationId }: StockFilters) {
  return useInfiniteQuery({
    queryKey: ["hardware-stock", owner, q, category ?? null, locationId ?? null],
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ owner, q });
      if (category) params.set("category", category);
      if (locationId) params.set("location_id", String(locationId));
      if (pageParam) params.set("cursor", pageParam);
      return api.get<HardwareStockPage>(`/hardware-stock?${params}`, { signal });
    },
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
  });
}

export const groupKey = (row: HardwareStockOut) => `${row.owner.id}:${row.hardware.id}`;

/** Puts a changed row where it is listed, without reading every page again. */
function replace(data: InfiniteData<HardwareStockPage> | undefined, next: HardwareStockOut) {
  if (!data) return data;
  return {
    ...data,
    pages: data.pages.map((page) => ({
      ...page,
      items: page.items.map((row) => {
        if (groupKey(row) === groupKey(next)) return next;
        const sameSize = row.owner.id === next.owner.id && row.base_key === next.base_key;
        return sameSize ? { ...row, size_total: next.size_total } : row;
      }),
    })),
  };
}

export function usePatchStock(partId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    // One at a time per row, so the answers come back in order.
    scope: { id: `hardware-stock-${partId}` },
    mutationFn: (body: HardwareStockPatchIn) => api.patch<HardwareStockOut>(`/hardware-stock/${partId}`, body),
    onSuccess: (row) => {
      queryClient.setQueriesData<InfiniteData<HardwareStockPage>>({ queryKey: ["hardware-stock"] }, (data) => replace(data, row));
    },
  });
}

function useRefreshStock() {
  const queryClient = useQueryClient();
  return () => {
    for (const key of ["hardware-stock", "hardware", "guide-build", "projects"]) {
      void queryClient.invalidateQueries({ queryKey: [key] });
    }
  };
}

export function useSaveStock() {
  const refresh = useRefreshStock();
  return useMutation({
    meta: { silentError: true },
    mutationFn: async (entry: HardwareStockEntryIn) => {
      const { results } = await api.post<HardwareStockSaveOut>("/hardware-stock", { entries: [entry] });
      return results[0];
    },
    onSuccess: refresh,
  });
}

export function useDeleteStock() {
  const refresh = useRefreshStock();
  return useMutation({
    mutationFn: (partId: number) => api.delete<void>(`/hardware-stock/${partId}`),
    onSuccess: refresh,
  });
}

export function useExportStock() {
  return useMutation({
    mutationFn: async () => downloadBlob(await fetchBlob("/hardware-stock/export.csv"), "hardware-stock.csv"),
  });
}
