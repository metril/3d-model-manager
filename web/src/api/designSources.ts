/** Design source details of a file (`/api/files/{id}/design-source`). */
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";

import { useAuth } from "@/api/auth";
import { api } from "@/api/client";
import { modelQueryOptions } from "@/api/library";
import type { BlobFormat, ModelDetail } from "@/api/types";

export const UNITS = ["mm", "cm", "m", "um", "in", "ft", "yd"] as const;

export type SourceValue = string | number | boolean;

export interface SourceLink {
  path: string;
  part: string | null;
}

export interface DesignSourceFields {
  tool: string | null;
  tool_version: string | null;
  design_name: string | null;
  units: string | null;
  url: string | null;
  notes: string;
  parameters: Record<string, SourceValue>;
  extra: Record<string, SourceValue>;
  links: SourceLink[];
}

export interface DesignSource extends DesignSourceFields {
  marked: boolean;
  file_id: number;
  path: string;
  version: number | null;
  label: string | null;
}

export interface PartSummary {
  key: string;
  name: string;
}

const queryKey = (fileId: number) => ["design-source", fileId] as const;

/** `null` when the file is not a design source (204). Always refetched on mount:
 * the version in it is what a save is checked against. */
export function useDesignSource(fileId: number) {
  return useQuery({
    queryKey: queryKey(fileId),
    queryFn: async () => (await api.get<DesignSource | undefined>(`/files/${fileId}/design-source`)) ?? null,
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
  });
}

/** Writes the whole record (`null` unmarks). `version` is what was loaded, `null` to create. */
export function useSaveDesignSource(slug: string, fileId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    // The dialog shows its own errors, and words a conflict itself.
    meta: { silentError: true },
    mutationFn: ({ fields, version }: { fields: DesignSourceFields | null; version: number | null }) =>
      api.put<DesignSource>(`/files/${fileId}/design-source`, fields ?? { marked: false }, {
        headers: version === null ? { "If-None-Match": "*" } : { "If-Match": `"v${version}"` },
      }),
    onSuccess: async (saved) => {
      queryClient.setQueryData(queryKey(fileId), saved.marked ? saved : null);
      // The row's label comes with the model.
      await queryClient.invalidateQueries({ queryKey: modelQueryOptions(slug).queryKey });
    },
  });
}

/** Parts of each multi-part blob, by hash. A blob without ready parts has none. */
export function useLinkParts(blobs: { hash: string; format: BlobFormat }[]) {
  const hashes = [...new Set(blobs.filter((b) => b.format === "3mf" || b.format === "step").map((b) => b.hash))];
  const results = useQueries({
    queries: hashes.map((hash) => ({
      queryKey: ["blob-parts", hash],
      queryFn: () => api.get<{ parts: PartSummary[] }>(`/blobs/${hash}/parts`),
      retry: false,
      staleTime: 60_000,
    })),
  });
  return new Map(hashes.map((hash, i) => [hash, results[i].data?.parts ?? []]));
}

/** Who may edit a model's source details: its owner or an admin, with write access. */
export function useCanEditSource(model: ModelDetail): boolean {
  const { data: me, can } = useAuth();
  return can("library:write") && (can("admin") || (!!me && model.created_by_user_id === me.id));
}
