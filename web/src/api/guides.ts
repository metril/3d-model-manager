/** A version's assembly guide (one document per version). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, ApiError } from "@/api/client";
import type { GuideIn, GuideOut, GuideProgress, GuideTickKind } from "@/api/types";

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

export const progressKey = (revisionId: number | undefined) => ["guide-progress", revisionId] as const;
const progressUrl = (revisionId: number) => `/revisions/${revisionId}/guide/progress`;
export const NO_PROGRESS: GuideProgress = { step: [], part: [], item: [], tool: [] };

export interface GuideTick {
  kind: GuideTickKind;
  id: string;
  done: boolean;
}

function ticked(progress: GuideProgress, { kind, id, done }: GuideTick): GuideProgress {
  const rest = progress[kind].filter((other) => other !== id);
  return { ...progress, [kind]: done ? [...rest, id] : rest };
}

export function useGuideProgress(revisionId: number | undefined) {
  return useQuery({
    queryKey: progressKey(revisionId),
    queryFn: ({ signal }) => api.get<GuideProgress>(progressUrl(revisionId!), { signal }),
    enabled: revisionId !== undefined,
    retry: false,
  });
}

/** One tick, shown at once and taken back if the server refuses it. */
export function useGuideTick(revisionId: number) {
  const queryClient = useQueryClient();
  const key = progressKey(revisionId);
  const apply = (tick: GuideTick) =>
    queryClient.setQueryData<GuideProgress>(key, (old) => ticked(old ?? NO_PROGRESS, tick));
  return useMutation({
    mutationKey: key,
    mutationFn: (tick: GuideTick) => api.put<GuideProgress>(progressUrl(revisionId), tick),
    onMutate: async (tick) => {
      await queryClient.cancelQueries({ queryKey: key });
      apply(tick);
    },
    // Undo only this tick: others may be in flight.
    onError: (_error, tick) => void apply({ ...tick, done: !tick.done }),
    onSettled: () => {
      if (queryClient.isMutating({ mutationKey: key }) === 1) return queryClient.invalidateQueries({ queryKey: key });
    },
  });
}

/** "Start over": clears this user's ticks. */
export function useResetGuideProgress(revisionId: number) {
  const queryClient = useQueryClient();
  const key = progressKey(revisionId);
  return useMutation({
    mutationKey: key,
    mutationFn: () => api.delete<void>(progressUrl(revisionId)),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: key });
      const before = queryClient.getQueryData<GuideProgress>(key);
      queryClient.setQueryData(key, NO_PROGRESS);
      return { before };
    },
    onError: (_error, _variables, context) => void queryClient.setQueryData(key, context?.before),
    onSettled: () => queryClient.invalidateQueries({ queryKey: key }),
  });
}
