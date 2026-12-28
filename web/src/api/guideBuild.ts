/** One's own build of a model's guide: what is printed, missing and what it costs. */
import { useRef } from "react";
import { skipToken, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import { NO_PROGRESS, progressKey } from "@/api/guides";
import type { GuideBuild, GuideBuildFinishIn, GuideBuildFinishOut } from "@/api/types";

export const buildKey = (modelId: number, revisionId: number) => ["guide-build", modelId, revisionId] as const;
/** The build finished last in this session, for Undo. */
const finishedKey = (revisionId: number) => ["guide-build-finished", revisionId] as const;
const url = (revisionId: number) => `/revisions/${revisionId}/guide/build`;
/** Saving, finishing and undoing reach the server in the order they were made. */
const scope = (revisionId: number) => ({ id: `guide-build-${revisionId}` });

export function useGuideBuild(modelId: number, revisionId: number) {
  return useQuery({
    queryKey: buildKey(modelId, revisionId),
    queryFn: ({ signal }) => api.get<GuideBuild>(url(revisionId), { signal }),
    retry: false,
  });
}

export function useBuildActions(modelId: number, revisionId: number) {
  const queryClient = useQueryClient();
  const key = buildKey(modelId, revisionId);
  const finished = useQuery<number | null>({ queryKey: finishedKey(revisionId), queryFn: skipToken });

  const show = async (build: GuideBuild) => {
    await queryClient.cancelQueries({ queryKey: key });
    queryClient.setQueryData(key, build);
  };
  const reread = () => queryClient.invalidateQueries({ queryKey: key });

  const setCopies = useMutation({
    mutationKey: key,
    scope: scope(revisionId),
    mutationFn: (copies: number) => api.put<GuideBuild>(url(revisionId), { copies }),
    onSuccess: show,
  });
  const finish = useMutation({
    mutationKey: key,
    scope: scope(revisionId),
    mutationFn: () => {
      // Read when sent: a change of copies saved just before counts.
      const build = queryClient.getQueryData<GuideBuild>(key)!;
      const body: GuideBuildFinishIn = { build: build.id, started_at: build.started_at, copies: build.copies, take: [] };
      return api.post<GuideBuildFinishOut>(`${url(revisionId)}/finish`, body);
    },
    onSuccess: async (out) => {
      queryClient.setQueryData(finishedKey(revisionId), out.id);
      await queryClient.cancelQueries({ queryKey: progressKey(revisionId) });
      queryClient.setQueryData(progressKey(revisionId), NO_PROGRESS);
      await reread();
    },
    onError: reread,
  });
  const undo = useMutation({
    mutationKey: key,
    scope: scope(revisionId),
    mutationFn: (id: number) => api.post<GuideBuild>(`/guide-builds/${id}/undo`),
    onSuccess: async (build) => {
      await show(build);
      await queryClient.invalidateQueries({ queryKey: progressKey(revisionId) });
    },
    onError: reread,
    onSettled: () => queryClient.setQueryData(finishedKey(revisionId), null),
  });
  // A repeat while one is under way is dropped: the page hears of it a tick later.
  const running = useRef(false);
  const once = (send: (done: { onSettled: () => void }) => void) => {
    if (running.current) return;
    running.current = true;
    send({ onSettled: () => (running.current = false) });
  };
  return {
    setCopies,
    finish: { isPending: finish.isPending, send: () => once((done) => finish.mutate(undefined, done)) },
    undo: { isPending: undo.isPending, send: (id: number) => once((done) => undo.mutate(id, done)) },
    finished: finished.data ?? null,
  };
}
