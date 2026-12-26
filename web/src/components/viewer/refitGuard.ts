/** Pure guards + scheduling for camera refits and interaction LOD (see `ModelViewer`). */
import type * as THREE from "three";
export interface BoxLike {
  min: { x: number; y: number; z: number };
  max: { x: number; y: number; z: number };
}
export type Vec3Like = { x: number; y: number; z: number };

export const MIN_FIT_PX = 2;

export const isFiniteVec = (v: Vec3Like) => Number.isFinite(v.x) && Number.isFinite(v.y) && Number.isFinite(v.z);

/** A fit is only safe with a laid-out panel (aspect 0/NaN poisons the camera) and a real box. */
export function canFit(size: { width: number; height: number }, box: BoxLike | null): boolean {
  if (size.width < MIN_FIT_PX || size.height < MIN_FIT_PX) return false;
  if (!box) return true; // caller falls back to the scene measure; the pose guard backstops it
  if (!isFiniteVec(box.min) || !isFiniteVec(box.max)) return false;
  return box.max.x >= box.min.x && box.max.y >= box.min.y && box.max.z >= box.min.z;
}

/**
 * Stable integer key for the set of loaded part boxes (id + rounded min/max).
 * Changes whenever a part's GEOMETRY changes even if the part COUNT doesn't
 * (e.g. a plate swap replaces one GLB with another), so `Center`'s cacheKey
 * and the refit trigger re-measure instead of keeping the previous model's
 * centre/scale.
 */
export function boxesKey(entries: Iterable<readonly [number, BoxLike]>): number {
  let h = 2166136261;
  const mix = (n: number) => {
    h = Math.imul(h ^ (Math.round(n * 1000) | 0), 16777619);
  };
  for (const [id, { min, max }] of entries) {
    mix(id);
    mix(min.x);
    mix(min.y);
    mix(min.z);
    mix(max.x);
    mix(max.y);
    mix(max.z);
  }
  return h >>> 0;
}

/**
 * Runs `run` immediately for explicit triggers (`now`) and after `delay` of
 * quiet for resize triggers (`debounced`). Either is held back while a
 * gesture is active and flushed (once) by `gestureEnd`.
 */
export function createRefitScheduler(opts: {
  delay: number;
  isGestureActive: () => boolean;
  run: (kind: "now" | "debounced") => void;
}) {
  let timer: ReturnType<typeof setTimeout> | null = null;
  let held: "now" | "debounced" | null = null;
  const clear = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
  };
  const fire = (kind: "now" | "debounced") => {
    if (opts.isGestureActive()) {
      held = held === "now" ? "now" : kind;
      return;
    }
    held = null;
    opts.run(kind);
  };
  return {
    request(kind: "now" | "debounced") {
      clear();
      if (kind === "now") return fire("now");
      timer = setTimeout(() => {
        timer = null;
        fire("debounced");
      }, opts.delay);
    },
    gestureEnd() {
      if (held && !timer) {
        const k = held;
        held = null;
        opts.run(k);
      }
    },
    cancel() {
      clear();
      held = null;
    },
  };
}

/** Remembers the last finite camera pose so a NaN-poisoned camera can be restored. */
export function createPoseGuard<T extends { position: Vec3Like; target: Vec3Like }>(
  snapshot: () => T | null,
  restore: (pose: T) => void,
) {
  let last: T | null = null;
  return {
    /** Call once per frame. Returns true if it had to restore. */
    check(): boolean {
      const cur = snapshot();
      if (!cur) return false;
      if (isFiniteVec(cur.position) && isFiniteVec(cur.target)) {
        last = cur;
        return false;
      }
      if (last) restore(last);
      return true;
    },
  };
}

/** Interaction level-of-detail: `interacting` true from first start until `restoreDelay` after the last end. */
export function createInteractionLod(restoreDelay: number, onChange: (interacting: boolean) => void) {
  let timer: ReturnType<typeof setTimeout> | null = null;
  let interacting = false;
  let active = false;
  const set = (v: boolean) => {
    if (interacting !== v) {
      interacting = v;
      onChange(v);
    }
  };
  return {
    start() {
      active = true;
      if (timer !== null) clearTimeout(timer);
      timer = null;
      set(true);
    },
    end() {
      active = false;
      if (timer !== null) clearTimeout(timer);
      timer = setTimeout(() => {
        timer = null;
        set(false);
      }, restoreDelay);
    },
    isActive: () => active,
    dispose() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
    },
  };
}

/**
 * Camera pose that keeps the same relative view after the scene's box changes
 * from `prev` to `next` (the explode slider): same direction, with distance (or
 * ortho zoom) and pan following the box. Works from the current pose, so the
 * user's own orbit, zoom and pan are kept. Null when there is nothing to follow.
 */
export function followBox(
  pose: { position: Vec3Like; target: Vec3Like; zoom: number },
  prev: BoxLike,
  next: BoxLike,
  ortho: boolean,
): { position: Vec3Like; target: Vec3Like; zoom: number } | null {
  const diagonal = (b: BoxLike) => Math.hypot(b.max.x - b.min.x, b.max.y - b.min.y, b.max.z - b.min.z);
  const ratio = diagonal(next) / diagonal(prev);
  if (!Number.isFinite(ratio) || ratio <= 0) return null;
  const move = (axis: "x" | "y" | "z") => (next.min[axis] + next.max[axis] - prev.min[axis] - prev.max[axis]) / 2;
  const target = { x: pose.target.x + move("x"), y: pose.target.y + move("y"), z: pose.target.z + move("z") };
  const dolly = ortho ? 1 : ratio;
  const place = (axis: "x" | "y" | "z") => target[axis] + (pose.position[axis] - pose.target[axis]) * dolly;
  return {
    position: { x: place("x"), y: place("y"), z: place("z") },
    target,
    zoom: ortho ? pose.zoom / ratio : pose.zoom,
  };
}

export const FIT_MARGIN = 1.2;

/**
 * Camera distance (to the box centre) at which a perspective camera sees the
 * box's whole bounding sphere with `margin` to spare. Depth-aware, unlike
 * drei's longest-edge formula, so a cube-ish box doesn't overflow.
 */
export function fitDistance(size: Vec3Like, fovDeg: number, aspect: number, margin = FIT_MARGIN): number {
  const radius = Math.hypot(size.x, size.y, size.z) / 2;
  const vHalf = (fovDeg * Math.PI) / 360;
  const hHalf = Math.atan(Math.tan(vHalf) * (aspect > 0 ? aspect : 1));
  return (margin * radius) / Math.sin(Math.min(vHalf, hHalf));
}

export const FLAT_RATIO = 0.15;
export const FLAT_MAX_ELEVATION_DEG = 15;
const ISO: Vec3Like = { x: 1, y: 1, z: 1 };
const TOP_ISO: Vec3Like = { x: 0.45, y: 1.6, z: 0.75 };

/** True when the box is a thin slab (e.g. coins on a bed): height << footprint. */
export function isFlatScene(size: Vec3Like): boolean {
  return size.y < FLAT_RATIO * Math.max(size.x, size.z);
}

/**
 * Direction (camera relative to target, Y-up) a fit should look from, or null to
 * keep the current one. `reset` (new plate / layout selection, nothing moved by the
 * user) picks iso, top-biased for flat scenes. Otherwise only a flat scene seen
 * within ~15 degrees of horizontal is rescued with a top-biased direction.
 */
export function pickFitDirection(opts: {
  current: Vec3Like;
  size: Vec3Like;
  reset: boolean;
  /** Allow the flat edge-on rescue (false for preset-driven / resize fits). Default true. */
  rescue?: boolean;
}): Vec3Like | null {
  const { current, size, reset, rescue = true } = opts;
  const flat = isFlatScene(size);
  if (reset) return flat ? TOP_ISO : ISO;
  if (!flat || !rescue) return null;
  const len = Math.hypot(current.x, current.y, current.z);
  if (!(len > 1e-9)) return TOP_ISO;
  const elevation = (Math.asin(Math.max(-1, Math.min(1, current.y / len))) * 180) / Math.PI;
  return Math.abs(elevation) < FLAT_MAX_ELEVATION_DEG ? TOP_ISO : null;
}

/** A fit consumes the iso reset only when the selection key changed (call it on a run that really fits). */
export const shouldResetView = (last: string | null, key: string): boolean => last !== key;

/** Tracks "has the user moved the camera" + "which selection was last framed".
 * `commit` must only be called once a fit really goes ahead -- a run that bails
 * out (no box, zero-sized panel) leaves the reset and the user's pose pending. */
export function createViewState() {
  let last: string | null = null;
  let touched = false;
  return {
    /** True when this selection should be reset to iso (never while a camera preset owns the view). */
    wantReset: (key: string, presetActive: boolean) => !presetActive && shouldResetView(last, key),
    commit(key: string) {
      last = key;
      touched = false;
    },
    markInteracted() {
      touched = true;
    },
    get interacted() {
      return touched;
    },
  };
}

/** Camera pose, kept so a rebuilt canvas returns to the same view. */
export interface SavedView {
  position: THREE.Vector3;
  target: THREE.Vector3;
  zoom: number;
  ortho: boolean;
  loadedCount: number;
  fitSignal: number;
  viewKey: string;
  interacted: boolean;
}

export function createViewMemory() {
  let last: SavedView | null = null;
  let held: SavedView | null = null;
  return {
    /** Call per frame; ignored while a restore is pending. */
    save(view: SavedView) {
      if (!held) last = view;
    },
    /** The canvas is being rebuilt. */
    hold() {
      held ??= last;
    },
    /** The view still to restore. A "Fit view" since it was saved drops it. */
    pending(fitSignal: number) {
      if (held && held.fitSignal !== fitSignal) held = null;
      return held;
    },
    done() {
      held = null;
    },
  };
}
