/** A version's assembly guide (one document per version). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, ApiError } from "@/api/client";
import type { GuideIn, GuideOut } from "@/api/types";

// Under "models", like the assembly: what refreshes a model refreshes this.
const queryKey = (revisionId: number | undefined) => ["models", "guide", revisionId] as const;

/** `null`: the version has no guide. */
export async function fetchGuide(revisionId: number, signal?: AbortSignal): Promise<GuideOut | null> {
  try {
    return await api.get<GuideOut>(`/revisions/${revisionId}/guide`, { signal });
  } catch (error) {
    if (error instanceof ApiError && error.status === 404 && error.code === "no_guide") return null;
    throw error;
  }
}

export function useGuide(revisionId: number | undefined) {
  return useQuery({
    queryKey: queryKey(revisionId),
    queryFn: ({ signal }) => fetchGuide(revisionId!, signal),
    enabled: revisionId !== undefined,
    retry: false,
  });
}

/** Writes the whole document. `version` is what was loaded, `null` to create. */
export function useSaveGuide(revisionId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    // The editor shows its own errors, and words a conflict itself.
    meta: { silentError: true },
    mutationFn: ({ guide, version }: { guide: GuideIn; version: number | null }) =>
      api.put<GuideOut>(`/revisions/${revisionId}/guide`, guide, {
        headers: version === null ? { "If-None-Match": "*" } : { "If-Match": `"v${version}"` },
      }),
    onSuccess: (saved) => queryClient.setQueryData(queryKey(revisionId), saved),
  });
}
