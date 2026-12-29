/** View state of a saved assembly (view, slider, step, hidden, selected) and
 * the parts it puts on the stage. Only picked colours are saved. */
import { useCallback, useMemo, useState } from "react";

import type { Assembly, AssemblyComponent, PickColor } from "@/api/assemblies";
import type { FileOut, GuidePart } from "@/api/types";
import type { GuidePlayback } from "@/components/viewer/guide/playback";
import type { GuideScene } from "@/components/viewer/guide/useGuideScene";
import {
  buildInstances,
  componentPose,
  componentsUnder,
  findView,
  isDrawable,
  viewSteps,
  type Box,
  type FileBox,
  type Instance,
} from "@/components/viewer/assembly/assemblyMath";
import { filamentColors, partTints, type PartColorMode } from "@/components/viewer/assembly/partTints";
import { GLB_CACHE_V, glbUrl, type ViewerPart } from "@/components/viewer/viewable";

export interface AssemblyInitial {
  viewId?: string;
  explode?: number;
  step?: number | null;
}

export interface NodeRef {
  id: string;
  kind: "group" | "component";
}

/** What the lazy scene needs. Stable while only the slider or visibility moves. */
export interface AssemblySceneModel {
  instances: Instance[];
  box: Box | null;
  shift: [number, number, number];
  selected: ReadonlySet<string>;
  /** By component id. */
  colors: ReadonlyMap<string, string>;
  /** Per instance id, mm in the document's Z-up frame. */
  offsets: ReadonlyMap<number, [number, number, number]>;
  onFail: (url: string) => void;
  /** A whole file's box, read off its loaded GLB. */
  onMeasured: (url: string, box: FileBox) => void;
  /** The model page's: drives the camera and guide playback. */
  playback?: GuidePlayback;
  /** Set during guide playback: it places the copies instead of `offsets`. */
  guide?: GuideScene;
}

export type ComponentBadge = "missing" | "changed" | "pending" | "failed";

const NONE: ReadonlySet<string> = new Set();
const NO_PARTS: GuidePart[] = [];
const NO_DOC: Assembly = { version: 0, revision_id: 0, groups: [], components: [], views: [] };

/** `null` while the version has no assembly. */
/** Alike but for their colours. */
function sameShape(a: AssemblyComponent[], b: AssemblyComponent[]) {
  return (
    a.length === b.length &&
    a.every((c, i) => (Object.keys({ ...c, ...b[i] }) as (keyof AssemblyComponent)[]).every((k) => k === "color" || c[k] === b[i][k]))
  );
}

export function useAssemblyView(
  saved: Assembly | null | undefined,
  files: FileOut[],
  initial?: AssemblyInitial,
  /** A change forgets all view state. */
  resetKey = "",
  /** The guide's, for their printed colours. */
  printed: Pick<GuidePart, "ref" | "color">[] = NO_PARTS,
  /** Saves a colour; absent for those who may not. */
  onPick?: PickColor,
) {
  const doc = saved ?? NO_DOC;
  // A colour is no reason to place, and re-clone, the parts again.
  const [shape, setShape] = useState(doc.components);
  if (shape !== doc.components && !sameShape(shape, doc.components)) setShape(doc.components);
  const [viewId, setViewId] = useState(initial?.viewId);
  const [explode, setExplode] = useState(initial?.explode ?? 0);
  const [rawStep, setStepState] = useState<number | null>(initial?.step ?? null);
  const [hidden, setHidden] = useState<ReadonlySet<string>>(NONE);
  const [isolated, setIsolated] = useState<NodeRef | null>(null);
  const [selectedRef, setSelected] = useState<NodeRef | null>(null);
  const [pointed, setPointed] = useState<NodeRef | null>(null);
  const [colorMode, setColorMode] = useState<PartColorMode>("part");
  const [failedUrls, setFailedUrls] = useState<ReadonlySet<string>>(NONE);

  const [measured, setMeasured] = useState<ReadonlyMap<string, FileBox>>(new Map());

  const [shownKey, setShownKey] = useState(resetKey);
  if (shownKey !== resetKey) {
    setShownKey(resetKey);
    setViewId(initial?.viewId);
    setExplode(initial?.explode ?? 0);
    setStepState(initial?.step ?? null);
    setHidden(NONE);
    setIsolated(null);
    setSelected(null);
    setFailedUrls(NONE);
    setMeasured(new Map());
  }

  const view = findView(doc, viewId);
  const steps = useMemo(() => viewSteps(view), [view]);
  const step = rawStep !== null && steps.includes(rawStep) ? rawStep : null;

  const scene = useMemo(
    () =>
      buildInstances(
        shape,
        (c: AssemblyComponent) => {
          const file = files.find((f) => f.blob_hash === c.blob_hash);
          return file ? glbUrl(file) : `/api/blobs/${c.blob_hash}/glb?v=${GLB_CACHE_V}`;
        },
        measured,
      ),
    [shape, files, measured],
  );

  const under = useCallback(
    (ref: NodeRef) => componentsUnder(ref.id, ref.kind, doc.groups, shape),
    [doc.groups, shape],
  );
  const effectiveHidden = useMemo<ReadonlySet<string>>(() => {
    if (!isolated) return hidden;
    const keep = new Set(under(isolated));
    return new Set(shape.filter((c) => !keep.has(c.id)).map((c) => c.id));
  }, [shape, hidden, isolated, under]);

  const selected = useMemo<ReadonlySet<string>>(
    () =>
      selectedRef || pointed
        ? new Set([...(selectedRef ? under(selectedRef) : []), ...(pointed ? under(pointed) : [])])
        : NONE,
    [selectedRef, pointed, under],
  );

  const parts: ViewerPart[] = useMemo(
    () =>
      scene.instances.map((instance) => ({
        id: instance.id,
        url: instance.url,
        visible: !effectiveHidden.has(instance.componentId) && !componentPose(view, instance.componentId, 0, step).hidden,
      })),
    [scene, effectiveHidden, view, step],
  );

  /** Per instance, in the document's frame. */
  const offsets = useMemo(
    () => new Map(scene.instances.map((i) => [i.id, componentPose(view, i.componentId, explode, step).offset])),
    [scene, view, explode, step],
  );

  const onFail = useCallback((url: string) => {
    setFailedUrls((prev) => (prev.has(url) ? prev : new Set(prev).add(url)));
  }, []);

  /** The stage is leaving: a failed load is retried next time. */
  const clearFailed = useCallback(() => setFailedUrls(NONE), []);

  // One url is one blob, so its box never changes.
  const onMeasured = useCallback((url: string, box: FileBox) => {
    setMeasured((prev) => (prev.has(url) ? prev : new Map(prev).set(url, box)));
  }, []);

  const filaments = useMemo(() => filamentColors(shape, files), [shape, files]);
  const colors = useMemo(
    () => partTints(doc.components, colorMode, printed, filaments),
    [doc.components, colorMode, printed, filaments],
  );
  const picked = useMemo(() => new Set(doc.components.filter((c) => c.color).map((c) => c.id)), [doc.components]);

  const sceneModel: AssemblySceneModel = useMemo(
    () => ({ ...scene, selected, colors, offsets, onFail, onMeasured }),
    [scene, selected, colors, offsets, onFail, onMeasured],
  );

  const badges = useMemo(() => {
    const failed = new Set(scene.instances.filter((i) => failedUrls.has(i.url)).map((i) => i.componentId));
    const map = new Map<string, ComponentBadge>();
    for (const c of doc.components) {
      if (failed.has(c.id)) map.set(c.id, "failed");
      else if (c.status !== "ok") map.set(c.id, c.status);
      else if (!isDrawable(c)) map.set(c.id, "failed");
    }
    return map;
  }, [doc, scene, failedUrls]);

  /** Flips the eye of a row, starting from what is on screen now. */
  function toggleHidden(ref: NodeRef) {
    const ids = under(ref);
    const next = new Set(effectiveHidden);
    const show = ids.every((id) => next.has(id));
    for (const id of ids) {
      if (show) next.delete(id);
      else next.add(id);
    }
    setHidden(next);
    setIsolated(null);
  }

  if (!saved) return null;

  return {
    doc,
    view,
    setViewId,
    explode,
    setExplode,
    steps,
    step,
    setStep(next: number | null) {
      setStepState(next);
      if (next !== null) setExplode(1);
    },
    under,
    hidden: effectiveHidden,
    toggleHidden,
    isolated,
    toggleIsolated(ref: NodeRef) {
      setIsolated((prev) => (prev?.id === ref.id && prev.kind === ref.kind ? null : ref));
    },
    canShowAll: isolated !== null || hidden.size > 0,
    showAll() {
      setIsolated(null);
      setHidden(NONE);
    },
    /** The row under the pointer or focus, marked in 3D. */
    point: setPointed,
    colors,
    picked,
    canPick: onPick !== undefined,
    /** `null`: back to the automatic one. */
    pick(id: string, color: string | null) {
      onPick?.(id, color);
    },
    colorMode,
    setColorMode,
    hasPrinted: filaments.size > 0 || printed.some((p) => p.color),
    selectedRef,
    select(ref: NodeRef) {
      setSelected((prev) => (prev?.id === ref.id && prev.kind === ref.kind ? null : ref));
    },
    badges,
    clearFailed,
    parts,
    scene: sceneModel,
    /** The URL state of the pop-out window. */
    windowParams(): Record<string, string> {
      const params: Record<string, string> = { asm: "1" };
      if (view) params.av = view.id;
      if (step !== null) params.st = String(step);
      if (explode !== 0) params.ex = explode.toFixed(2);
      return params;
    },
  };
}

export type AssemblyViewState = NonNullable<ReturnType<typeof useAssemblyView>>;
