/** A version's saved assembly (read only). Shapes mirror the backend's
 * assembly document plus the per-component state computed on read. */
import { useMemo } from "react";
import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { api, ApiError } from "@/api/client";

export type Vec3 = [number, number, number];

/** mm, native Z-up: `p' = R p + position`, `rotation` is `[x, y, z, w]`. */
export interface Placement {
  position: Vec3;
  rotation: [number, number, number, number];
}

export type ComponentStatus = "ok" | "changed" | "missing" | "pending";

export interface AssemblyComponent {
  id: string;
  name: string;
  group: string | null;
  ref: { path: string; part: string | null };
  placements?: Placement[];
  /** Saved "#rrggbb"; null: its own. */
  color?: string | null;
  status: ComponentStatus;
  file_id: number | null;
  blob_hash: string | null;
  format: string | null;
  /** Node in the blob's parts scene; null for a whole file. */
  node: string | null;
  /** In file coordinates, before `placements`. */
  bbox: [Vec3, Vec3] | null;
}

export interface AssemblyGroup {
  id: string;
  name: string;
  parent: string | null;
}

export interface AssemblyMove {
  component: string;
  direction: Vec3;
  distance: number;
  step?: number | null;
}

export interface AssemblyView {
  id: string;
  name: string;
  moves: AssemblyMove[];
}

export interface Assembly {
  version: number;
  revision_id: number;
  groups: AssemblyGroup[];
  components: AssemblyComponent[];
  views: AssemblyView[];
}

/** `null`: the version has no assembly (204, empty, or an unknown route). */
export async function fetchAssembly(revisionId: number, signal?: AbortSignal): Promise<Assembly | null> {
  try {
    const doc = await api.get<Assembly | undefined>(`/revisions/${revisionId}/assembly`, { signal });
    return doc?.components?.length ? doc : null;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

const assemblyKey = (revisionId: number | undefined) => ["models", "assembly", revisionId] as const;

export function useAssembly(revisionId: number | undefined) {
  return useQuery({
    // Under "models": the events that refresh a model (a conversion finishing)
    // also refresh its parts' state.
    queryKey: assemblyKey(revisionId),
    queryFn: ({ signal }) => fetchAssembly(revisionId!, signal),
    enabled: revisionId !== undefined,
    retry: false,
  });
}

export type PickColor = (componentId: string, color: string | null) => void;

/** How long a colour has to rest before it is sent. */
export const COLOR_SAVE_MS = 400;

/** Shows a pick at once and saves it: one request per pause, in order, the last
 * pick wins, and a failure puts the server's colour back. Outlives the views. */
function colorSaver(client: QueryClient, revisionId: number): PickColor {
  const key = assemblyKey(revisionId);
  /** Picks the server has not answered for. */
  const open = new Map<string, { color: string | null }>();
  /** What it had before them. */
  const saved = new Map<string, string | null>();
  const unsent = new Set<string>();
  let timer: ReturnType<typeof setTimeout> | undefined;

  const write = (colors: ReadonlyMap<string, string | null>) =>
    client.setQueryData<Assembly | null>(key, (doc) =>
      doc && { ...doc, components: doc.components.map((c) => (colors.has(c.id) ? { ...c, color: colors.get(c.id) } : c)) },
    );
  const openColors = () => new Map([...open].map(([id, pick]) => [id, pick.color]));
  const patch = (picks: ReadonlyMap<string, { color: string | null }>, keepalive?: boolean) =>
    api.patch<Assembly>(
      `/revisions/${revisionId}/assembly/colors`,
      { colors: Object.fromEntries([...picks].map(([id, pick]) => [id, pick.color])) },
      { keepalive },
    );

  // Leaving (a closed pop-out too) would drop what still waits for its turn.
  window.addEventListener("pagehide", () => {
    if (open.size === 0) return;
    clearTimeout(timer);
    unsent.clear();
    void patch(open, true).catch(() => {});
  });

  function send() {
    const batch = new Map([...unsent].map((id) => [id, open.get(id)!]));
    unsent.clear();
    const mutation = client.getMutationCache().build(client, {
      // One at a time, so an older answer never lands after a newer one.
      scope: { id: `assembly-colors-${revisionId}` },
      mutationFn: () => patch(batch),
      onSuccess: async (doc: Assembly) => {
        // A refetch begun before the save still holds the old colour.
        await client.cancelQueries({ queryKey: key });
        for (const [id, pick] of batch) {
          saved.set(id, pick.color);
          if (open.get(id) === pick) open.delete(id);
        }
        client.setQueryData(key, doc);
        write(openColors());
      },
      // The global MutationCache handler toasts.
      onError: () => {
        const back = new Map<string, string | null>();
        for (const [id, pick] of batch) {
          if (open.get(id) !== pick) continue;
          back.set(id, saved.get(id) ?? null);
          open.delete(id);
        }
        write(back);
      },
    });
    void mutation.execute(undefined).catch(() => {});
  }

  return (componentId, color) => {
    if (!open.has(componentId)) {
      const doc = client.getQueryData<Assembly | null>(key);
      saved.set(componentId, doc?.components.find((c) => c.id === componentId)?.color ?? null);
    }
    void client.cancelQueries({ queryKey: key });
    open.set(componentId, { color });
    unsent.add(componentId);
    write(new Map([[componentId, color]]));
    clearTimeout(timer);
    // A reset is one press, not a drag.
    if (color === null) send();
    else timer = setTimeout(send, COLOR_SAVE_MS);
  };
}

const savers = new WeakMap<QueryClient, Map<number, PickColor>>();

/** `undefined` where colours can't be picked. */
export function useColorPick(revisionId: number | undefined, allowed: boolean): PickColor | undefined {
  const client = useQueryClient();
  return useMemo(() => {
    if (!allowed || revisionId === undefined) return undefined;
    let mine = savers.get(client);
    if (!mine) savers.set(client, (mine = new Map()));
    let pick = mine.get(revisionId);
    if (!pick) mine.set(revisionId, (pick = colorSaver(client, revisionId)));
    return pick;
  }, [client, revisionId, allowed]);
}
