/** Comments on an assembly guide: paged, apart from the guide itself, so that
 * writing or resolving one reads no step again. */
import { useInfiniteQuery, useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import { outlineKey } from "@/api/guides";
import type {
  GuideComment,
  GuideCommentsEvent,
  GuideCommentState,
  GuideCommentsPage,
  GuideOutline,
} from "@/api/types";

export const commentsKey = (revisionId: number) => ["guide-comments", revisionId] as const;

/** An event of a change, here or elsewhere: the lists are read again, and the
 * counts are put into the cached outline, which is far too large to reread. */
export function guideCommentsChanged(queryClient: QueryClient, event: GuideCommentsEvent) {
  const key = outlineKey(event.revision_id);
  // An answer on its way may hold the old counts: ask again instead.
  if (queryClient.getQueryState(key)?.fetchStatus === "fetching") {
    void queryClient.invalidateQueries({ queryKey: key });
  } else {
    queryClient.setQueryData<GuideOutline | null>(key, (old) => old && withCounts(old, event));
  }
  return queryClient.invalidateQueries({ queryKey: commentsKey(event.revision_id) });
}

function withCounts(outline: GuideOutline, event: GuideCommentsEvent): GuideOutline {
  const { step_id, step_open_comments } = event;
  return {
    ...outline,
    open_comments: event.open_comments,
    sections: outline.sections.map((section) =>
      section.steps.some((s) => s.id === step_id)
        ? {
            ...section,
            steps: section.steps.map((s) => (s.id === step_id ? { ...s, open_comments: step_open_comments! } : s)),
          }
        : section,
    ),
  };
}

/** Newest first; without a step, those of the whole guide. */
export function useGuideComments(revisionId: number, state: GuideCommentState, stepId?: string) {
  return useInfiniteQuery({
    queryKey: [...commentsKey(revisionId), state, stepId ?? null],
    queryFn: ({ pageParam, signal }) => {
      const search = new URLSearchParams({ state });
      if (stepId) search.set("step_id", stepId);
      if (pageParam) search.set("cursor", pageParam);
      return api.get<GuideCommentsPage>(`/revisions/${revisionId}/guide/comments?${search}`, { signal });
    },
    initialPageParam: "",
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
}

function useCommentMutation<V, R>(revisionId: number, mutationFn: (variables: V) => Promise<R>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn,
    onSuccess: () => {
      // The counts come with the event; without one, the next read has them.
      void queryClient.invalidateQueries({ queryKey: outlineKey(revisionId), refetchType: "none" });
      return queryClient.invalidateQueries({ queryKey: commentsKey(revisionId) });
    },
  });
}

export const useAddGuideComment = (revisionId: number) =>
  useCommentMutation(revisionId, (body: { body: string; step_id?: string }) =>
    api.post<GuideComment>(`/revisions/${revisionId}/guide/comments`, body),
  );

export const usePatchGuideComment = (revisionId: number) =>
  useCommentMutation(revisionId, ({ id, ...change }: { id: number; body?: string; resolved?: boolean }) =>
    api.patch<GuideComment>(`/guide-comments/${id}`, change),
  );

export const useDeleteGuideComment = (revisionId: number) =>
  useCommentMutation(revisionId, (id: number) => api.delete<void>(`/guide-comments/${id}`));
