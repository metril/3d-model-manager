/** One's own build of a model's guide: what is printed, missing and what it costs. */
import { useRef } from "react";
import { skipToken, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import { NO_PROGRESS, progressKey } from "@/api/guides";
import type { GuideBuild, GuideBuildFinishIn, GuideBuildFinishOut } from "@/api/types";

export const buildKey = (modelId: number, revisionId: number) => ["guide-build", modelId, revisionId] as const;
/** Which build a question was about. It has no id until something is saved. */
export type BuildPin = Pick<GuideBuild, "id" | "started_at">;
/** The build finished last in this session, for Undo. */
export interface Finished {
  id: number;
  /** It took something from stock. */
  stock: boolean;
}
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
  const finished = useQuery<Finished | null>({ queryKey: finishedKey(revisionId), queryFn: skipToken });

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
    mutationFn: ({ pin, take }: { pin: BuildPin; take: (build: GuideBuild) => GuideBuildFinishIn["take"] }) => {
      // Read when sent: a change of copies saved just before counts.
      const build = queryClient.getQueryData<GuideBuild>(key)!;
      // The server refuses another build than the one the caller was shown.
      const body: GuideBuildFinishIn = { build: pin.id ?? build.id, started_at: pin.started_at, copies: build.copies, take: take(build) };
      return api.post<GuideBuildFinishOut>(`${url(revisionId)}/finish`, body);
    },
    onSuccess: async (out) => {
      queryClient.setQueryData(finishedKey(revisionId), { id: out.id, stock: !!out.used?.length });
      void queryClient.invalidateQueries({ queryKey: ["hardware-stock"] });
      await queryClient.cancelQueries({ queryKey: progressKey(revisionId) });
      queryClient.setQueryData(progressKey(revisionId), NO_PROGRESS);
      await reread();
    },
    // A short stock: what is there now is read again.
    onError: async () => {
      await queryClient.invalidateQueries({ queryKey: ["hardware-stock"] });
      await reread();
    },
  });
  const undo = useMutation({
    mutationKey: key,
    scope: scope(revisionId),
    mutationFn: (id: number) => api.post<GuideBuild>(`/guide-builds/${id}/undo`),
    onSuccess: async (build) => {
      await show(build);
      void queryClient.invalidateQueries({ queryKey: ["hardware-stock"] });
      await queryClient.invalidateQueries({ queryKey: progressKey(revisionId) });
    },
    onError: reread,
    onSettled: () => queryClient.setQueryData(finishedKey(revisionId), null),
  });
  // A repeat while one is under way is dropped: the page hears of it a tick later.
  const running = useRef(false);
  const once = (send: (done: () => void) => void) => {
    if (running.current) return;
    running.current = true;
    send(() => (running.current = false));
  };
  return {
    setCopies,
    finish: {
      isPending: finish.isPending,
      send: (
        pin: BuildPin,
        take: (build: GuideBuild) => GuideBuildFinishIn["take"],
        then: { onSuccess: () => void; onError: (error: unknown) => void },
      ) =>
        once((done) =>
          finish.mutate({ pin, take }, {
            onSuccess: then.onSuccess,
            onError: then.onError,
            onSettled: done,
          }),
        ),
    },
    undo: {
      isPending: undo.isPending,
      send: (id: number, onSuccess?: () => void) => once((done) => undo.mutate(id, { onSuccess, onSettled: done })),
    },
    finished: finished.data ?? null,
  };
}
