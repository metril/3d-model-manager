/** The shared hardware catalogue. */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { HardwareCategory, HardwareOut, HardwareSpec } from "@/api/types";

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
