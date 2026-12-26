/** A version's saved assembly (read only). Shapes mirror the backend's
 * assembly document plus the per-component state computed on read. */
import { useQuery } from "@tanstack/react-query";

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

export function useAssembly(revisionId: number | undefined) {
  return useQuery({
    // Under "models": the events that refresh a model (a conversion finishing)
    // also refresh its parts' state.
    queryKey: ["models", "assembly", revisionId] as const,
    queryFn: ({ signal }) => fetchAssembly(revisionId!, signal),
    enabled: revisionId !== undefined,
    retry: false,
  });
}
