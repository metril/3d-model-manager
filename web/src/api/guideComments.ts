/** Comments on an assembly guide: paged, apart from the guide itself, so that
 * writing or resolving one reads no step again. */
import { useInfiniteQuery, useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import { outlineKey } from "@/api/guides";
import type { GuideComment, GuideCommentState, GuideCommentsPage } from "@/api/types";

export const commentsKey = (revisionId: number) => ["guide-comments", revisionId] as const;

/** After a change here or elsewhere: the lists, and the outline's counts. */
export function refreshGuideComments(queryClient: QueryClient, revisionId: number) {
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: commentsKey(revisionId) }),
    queryClient.invalidateQueries({ queryKey: outlineKey(revisionId) }),
  ]);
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
  return useMutation({ mutationFn, onSuccess: () => refreshGuideComments(queryClient, revisionId) });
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
