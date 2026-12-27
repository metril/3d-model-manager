/** Edit history of profiles and recipes: who changed what, and undo. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";

export type HistoryOwner = "profiles" | "recipes";

export interface HistoryEntry {
  version: number;
  at: string;
  by: string | null;
  by_ai: boolean;
  via_label: string | null;
  /** The row was made by this entry, so there is nothing to restore. */
  created: boolean;
  /** Versions after this one were removed: its changes are not all one author's. */
  gap?: boolean;
  /** Set on a copy the AI made: its source and what came along unchecked. */
  copied_from?: {
    name: string;
    owner: string | null;
    system?: boolean;
    outside_limits?: string[];
    gcode?: string[];
    no_limit?: string[];
    no_limit_more?: number;
    no_preset?: boolean;
  } | null;
  changes: { key: string; before: unknown; after: unknown }[];
}

export function useSlicerHistory(owner: HistoryOwner, id: number, enabled: boolean) {
  return useQuery({
    queryKey: [owner, "history", id] as const,
    queryFn: () => api.get<HistoryEntry[]>(`/${owner}/${id}/history`),
    enabled,
  });
}

/** Puts the row back to what `version` replaced. */
export function useRestoreVersion(owner: HistoryOwner, id: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (version: number) => api.post<unknown>(`/${owner}/${id}/history/${version}/restore`),
    onSuccess: async () => {
      // Recipes show their profiles' names, so both lists refetch.
      await Promise.all(
        ["profiles", "recipes"].map((key) => queryClient.invalidateQueries({ queryKey: [key] })),
      );
    },
  });
}
