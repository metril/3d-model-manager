/** A version's assembly guide (one document per version). */
import { useEffect, useMemo, useRef } from "react";
import {
  useInfiniteQuery,
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
  type QueryClient,
  type UseQueryResult,
} from "@tanstack/react-query";

import { api, ApiError } from "@/api/client";
import type {
  GuideMotionAction,
  GuideMotionPage,
  GuideOutline,
  GuidePatchIn,
  GuidePatchOut,
  GuideProgress,
  GuideStepFull,
  GuideStepsPage,
  GuideTickKind,
  GuideWarningsPage,
} from "@/api/types";

// Under "models", like the assembly: what refreshes a model refreshes this.
export const guideKey = (revisionId: number | undefined) => ["models", "guide", revisionId] as const;

/** Versions whose guide was emptied: it reads as none, yet saving over it
 * takes its version. */
const emptied = new Map<number, number>();
export const emptiedGuideVersion = (revisionId: number): number | null => emptied.get(revisionId) ?? null;

/** `null`: the version has no guide. */
async function fetchOrNone<T>(revisionId: number, path: string, signal?: AbortSignal): Promise<T | null> {
  try {
    const guide = await api.get<T>(`/revisions/${revisionId}/guide${path}`, { signal });
    emptied.delete(revisionId);
    return guide;
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 404 && error.code === "no_guide")) throw error;
    const version = /\d+/.exec(error.etag ?? "")?.[0];
    if (version) emptied.set(revisionId, Number(version));
    else emptied.delete(revisionId);
    return null;
  }
}

export const fetchGuideOutline = (revisionId: number, signal?: AbortSignal) =>
  fetchOrNone<GuideOutline>(revisionId, "/outline", signal);

export const progressKey = (revisionId: number | undefined) => ["guide-progress", revisionId] as const;
/** One guide's ticks reach the server in the order they were made. */
const progressScope = (revisionId: number) => ({ id: `guide-progress-${revisionId}` });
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
    scope: progressScope(revisionId),
    mutationFn: (tick: GuideTick) => api.put<GuideProgress>(progressUrl(revisionId), tick),
    onMutate: async (tick) => {
      await queryClient.cancelQueries({ queryKey: key });
      apply(tick);
    },
    // Undo only this tick: others may be in flight.
    onError: (_error, tick) => void apply({ ...tick, done: !tick.done }),
    onSettled: () => {
      // Not while another waits: the answer would undo what it shows.
      if (queryClient.isMutating({ mutationKey: key }) !== 1) return;
      void queryClient.invalidateQueries({ queryKey: key });
      // A first read still under way answers from before the tick, and
      // invalidating alone would keep it.
      void queryClient
        .cancelQueries({ queryKey: ["guide-build"] })
        .then(() => queryClient.invalidateQueries({ queryKey: ["guide-build"] }));
    },
  });
}

/** "Start over": clears this user's ticks. */
export function useResetGuideProgress(revisionId: number) {
  const queryClient = useQueryClient();
  const key = progressKey(revisionId);
  return useMutation({
    mutationKey: key,
    scope: progressScope(revisionId),
    mutationFn: () => api.delete<void>(progressUrl(revisionId)),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: key });
      const before = queryClient.getQueryData<GuideProgress>(key);
      queryClient.setQueryData(key, NO_PROGRESS);
      return { before };
    },
    onError: (_error, _variables, context) => void queryClient.setQueryData(key, context?.before),
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: key }),
        queryClient.invalidateQueries({ queryKey: ["guide-build"] }),
      ]),
  });
}

// -- reading in chunks ----------------------------------------------------
// A guide is never loaded whole: its outline, the steps in view, and the
// movements in pages.

export const outlineKey = (revisionId: number | undefined) => [...guideKey(revisionId), "outline"] as const;
export const warningsKey = (revisionId: number | undefined) => ["guide-warnings", revisionId] as const;
export const stepKey = (revisionId: number, id: string, version: number | undefined) =>
  ["guide-step", revisionId, id, version] as const;

/** `null`: the version has no guide. */
export function useGuideOutline(revisionId: number | undefined) {
  return useQuery({
    queryKey: outlineKey(revisionId),
    queryFn: ({ signal }) => fetchGuideOutline(revisionId!, signal),
    enabled: revisionId !== undefined,
    retry: false,
  });
}

/** An answer of another version than the outline: the outline is read again,
 * and only the steps it says have changed. */
function outlineIsStale(queryClient: QueryClient, revisionId: number) {
  void queryClient.invalidateQueries({ queryKey: outlineKey(revisionId) }, { cancelRefetch: false });
}

/** Steps asked for in the same tick go in one request. */
const STEPS_PER_REQUEST = 20;
interface Waiting {
  promise: Promise<{ step: GuideStepFull | undefined; version: number }>;
  resolve: (answer: { step: GuideStepFull | undefined; version: number }) => void;
  reject: (error: unknown) => void;
}
type Asked = Map<string, Waiting>;
const asked = new WeakMap<QueryClient, Map<number, Asked>>();

function askForStep(queryClient: QueryClient, revisionId: number, id: string) {
  let guides = asked.get(queryClient);
  if (!guides) asked.set(queryClient, (guides = new Map()));
  let batch = guides.get(revisionId);
  if (!batch) {
    guides.set(revisionId, (batch = new Map()));
    queueMicrotask(() => void send(guides, revisionId));
  }
  let waiting = batch.get(id);
  if (!waiting) {
    const handlers = {} as Omit<Waiting, "promise">;
    const promise: Waiting["promise"] = new Promise((resolve, reject) => Object.assign(handlers, { resolve, reject }));
    batch.set(id, (waiting = { promise, ...handlers }));
  }
  return waiting.promise;
}

async function send(guides: Map<number, Asked>, revisionId: number) {
  const batch = guides.get(revisionId)!;
  guides.delete(revisionId);
  const all = [...batch];
  for (let from = 0; from < all.length; from += STEPS_PER_REQUEST) {
    const some = all.slice(from, from + STEPS_PER_REQUEST);
    const ids = some.map(([id]) => encodeURIComponent(id)).join(",");
    try {
      const answer = await api.get<GuideStepsPage>(`/revisions/${revisionId}/guide/steps?ids=${ids}`);
      for (const [id, waiting] of some)
        waiting.resolve({ step: answer.steps.find((s) => s.id === id), version: answer.version });
    } catch (error) {
      for (const [, waiting] of some) waiting.reject(error);
    }
  }
}

/** Full steps by id, cached by step and by the version that last changed it.
 * An id the outline lacks is skipped. */
export function useGuideSteps(revisionId: number | undefined, ids: (string | undefined)[]) {
  const queryClient = useQueryClient();
  const outline = useGuideOutline(revisionId).data;
  const wanted = useMemo(() => {
    const versions = new Map(outline?.sections.flatMap((s) => s.steps.map((step) => [step.id, step.version])));
    return ids.filter((id): id is string => id !== undefined && versions.has(id)).map((id) => [id, versions.get(id)!] as const);
  }, [outline, ids]);
  return useQueries({
    queries: wanted.map(([id, version]) => ({
      queryKey: stepKey(revisionId!, id, version),
      queryFn: async () => {
        const answer = await askForStep(queryClient, revisionId!, id);
        if (answer.version !== outline!.version) outlineIsStale(queryClient, revisionId!);
        if (!answer.step) throw new Error("guide_changed");
        // Already newer than the outline: kept for when that catches up.
        if (answer.step.version !== version)
          queryClient.setQueryData(stepKey(revisionId!, id, answer.step.version), answer.step);
        return answer.step;
      },
      staleTime: Infinity,
      retry: false,
    })),
    combine: combineSteps,
  });
}

/** Outside the hook, so the map keeps its identity until a step changes. */
function combineSteps(results: UseQueryResult<GuideStepFull>[]) {
  return {
    steps: new Map(results.flatMap((r) => (r.data ? [[r.data.id, r.data] as const] : []))),
    isError: results.some((r) => r.isError),
    retry: () => results.forEach((r) => r.isError && void r.refetch()),
  };
}

/** Pages of a guide, by cursor. A cursor of an older version is refused: the
 * outline is read again and the pages start over under its version. */
function usePages<T extends { version: number; next_cursor: string | null }>(
  key: readonly unknown[],
  revisionId: number | undefined,
  path: string,
  enabled: boolean,
) {
  const queryClient = useQueryClient();
  return useInfiniteQuery({
    queryKey: key,
    queryFn: async ({ pageParam, signal }) => {
      try {
        const [name, query] = path.split("?");
        const search = new URLSearchParams(query);
        if (pageParam) search.set("cursor", pageParam);
        return await api.get<T>(`/revisions/${revisionId}/guide/${name}?${search}`, { signal });
      } catch (error) {
        if (error instanceof ApiError && error.code === "guide_changed") outlineIsStale(queryClient, revisionId!);
        throw error;
      }
    },
    initialPageParam: "",
    getNextPageParam: (page: T) => page.next_cursor ?? undefined,
    enabled: enabled && revisionId !== undefined,
    staleTime: Infinity,
    retry: 1,
  });
}

const NONE: string[] = [];

/** What playback needs of every action, loaded page after page. An action can
 * play once the pages up to it are in. After an edit, only the steps changed
 * since the pages were read are read again. */
export function useGuideMotion(revisionId: number | undefined, enabled = true) {
  const queryClient = useQueryClient();
  const outline = useGuideOutline(enabled ? revisionId : undefined).data;
  const key = useMemo(() => ["guide-motion", revisionId], [revisionId]);
  const query = usePages<GuideMotionPage>(
    key,
    revisionId,
    // The largest page the server gives: fewer round trips.
    "motion?limit=1000",
    enabled && outline != null,
  );
  const { data, error, hasNextPage, isFetching, isError, fetchNextPage, refetch } = query;
  useEffect(() => {
    if (hasNextPage && !isFetching && !isError) void fetchNextPage();
  }, [data, hasNextPage, isFetching, isError, fetchNextPage]);

  const read = data?.pages[0].version;
  const changed = useMemo(() => {
    if (read === undefined || !outline) return NONE;
    const ids = outline.sections.flatMap((s) => s.steps.filter((step) => step.version > read).map((step) => step.id));
    return ids.length ? ids : NONE;
  }, [outline, read]);
  // Read again from the start: pages of two versions, a cursor the server no
  // longer takes, or so much changed that the steps would be more requests.
  const startOver =
    data !== undefined &&
    (data.pages.some((page) => page.version !== read) ||
      (error instanceof ApiError && error.code === "guide_changed") ||
      changed.length > data.pages.length * STEPS_PER_REQUEST);
  useEffect(() => {
    if (startOver) void queryClient.resetQueries({ queryKey: key });
  }, [startOver, queryClient, key]);
  const newer = read !== undefined && outline != null && read > outline.version;
  useEffect(() => {
    if (newer) outlineIsStale(queryClient, revisionId!);
  }, [newer, queryClient, revisionId]);
  const edited = useGuideSteps(enabled ? revisionId : undefined, startOver ? NONE : changed);

  const loaded = useMemo(
    () => new Map<string, GuideMotionAction>(data?.pages.flatMap((p) => p.actions.map((a) => [a.id, a]))),
    [data],
  );
  const actions = useMemo(() => {
    if (!edited.steps.size) return loaded;
    const merged = new Map(loaded);
    for (const step of edited.steps.values())
      for (const action of step.actions) merged.set(action.id, { ...action, step: step.id });
    return merged;
  }, [loaded, edited.steps]);

  const failed = isError || edited.isError;
  const { retry: retryEdited } = edited;
  const again = useRef(retryEdited);
  useEffect(() => {
    again.current = retryEdited;
  });
  const retry = useMemo(
    () =>
      failed
        ? () => {
            again.current();
            if (isError) void (hasNextPage ? fetchNextPage() : refetch());
          }
        : null,
    [failed, isError, hasNextPage, fetchNextPage, refetch],
  );
  return { actions, retry };
}

/** Every step, page after page, for printing. Starts over when the guide
 * changes meanwhile; `steps` is null until all are in. */
export function useGuideAllSteps(revisionId: number | undefined, outline: GuideOutline | null | undefined) {
  const queryClient = useQueryClient();
  const key = useMemo(() => ["guide-print-steps", revisionId], [revisionId]);
  const query = usePages<GuideStepsPage>(key, revisionId, "steps?limit=100", outline != null);
  const { data, error, hasNextPage, isFetching, isError, fetchNextPage, refetch } = query;
  useEffect(() => {
    if (hasNextPage && !isFetching && !isError) void fetchNextPage();
  }, [data, hasNextPage, isFetching, isError, fetchNextPage]);

  const read = data?.pages[0].version;
  const startOver =
    read !== undefined &&
    outline != null &&
    (read < outline.version ||
      data!.pages.some((page) => page.version !== read) ||
      (error instanceof ApiError && error.code === "guide_changed"));
  useEffect(() => {
    if (startOver) void queryClient.resetQueries({ queryKey: key });
  }, [startOver, queryClient, key]);
  const newer = read !== undefined && outline != null && read > outline.version;
  useEffect(() => {
    if (newer) outlineIsStale(queryClient, revisionId!);
  }, [newer, queryClient, revisionId]);

  const loaded = useMemo(() => data?.pages.flatMap((page) => page.steps) ?? [], [data]);
  return {
    loaded,
    complete: data !== undefined && !hasNextPage && !startOver && !newer,
    isError: isError && !startOver,
    retry: () => void (hasNextPage ? fetchNextPage() : refetch()),
  };
}

/** Rereads the guides that show one of these catalogue entries, outline and
 * warnings: those on screen now, the others when next opened. A guide being
 * read may bring an old name, so it is read again too. */
export async function hardwareChanged(queryClient: QueryClient, ids: number[]) {
  const changed = new Set(ids);
  const hit = queryClient.getQueryCache().findAll({
    queryKey: ["models", "guide"],
    predicate: (query) =>
      query.state.fetchStatus !== "idle" ||
      !!(query.state.data as GuideOutline | null | undefined)?.items.some(
        (item) => item.hardware_id != null && changed.has(item.hardware_id),
      ),
  });
  const revisions = new Set(hit.map((query) => query.queryKey[2] as number));
  const keys = [...revisions].flatMap((id) => [guideKey(id), warningsKey(id)]);
  // Cancelled first: an answer on its way would count as fresh.
  await Promise.all(keys.map((queryKey) => queryClient.cancelQueries({ queryKey })));
  await Promise.all(keys.map((queryKey) => queryClient.invalidateQueries({ queryKey })));
}

/** Loaded while the list is open. */
export function useGuideWarnings(revisionId: number | undefined, open = true) {
  return usePages<GuideWarningsPage>(warningsKey(revisionId), revisionId, "warnings", open);
}

/** Changes part of a guide; `version` is what the changes were made against. */
export function usePatchGuide(revisionId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { silentError: true },
    /** `revision`: the version saved to, when it has moved on since. */
    mutationFn: ({ patch, version, revision = revisionId }: { patch: GuidePatchIn; version: number; revision?: number }) =>
      api.patch<GuidePatchOut>(`/revisions/${revision}/guide`, patch, {
        // Version 0 is no guide yet, which only this creates.
        headers: version ? { "If-Match": `"v${version}"` } : { "If-None-Match": "*" },
      }),
    onSuccess: (_out, { revision = revisionId }) => {
      emptied.delete(revision);
      void queryClient.invalidateQueries({ queryKey: guideKey(revision) });
      void queryClient.invalidateQueries({ queryKey: warningsKey(revision) });
      void queryClient.invalidateQueries({ queryKey: ["guide-build"] });
    },
  });
}
