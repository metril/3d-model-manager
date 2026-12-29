/**
 * Guide playback state, outside React: progress changes every frame and is read
 * straight off the store (scene, scrubber); everything else is a snapshot for
 * `useSyncExternalStore`. Nothing here is saved.
 */
import type { GuideCamera, GuideVector } from "@/api/types";
import type { ItemLike } from "@/components/viewer/guide/hardware";
import type { Placer } from "@/components/viewer/guide/placing";
import type { FlatAction } from "@/components/viewer/guide/guideMath";

export interface FullCameraPose {
  direction: GuideVector;
  up: GuideVector;
  target: GuideVector;
  distance: number;
}

/** Published by the scene while the saved assembly is on stage. */
export interface CameraApi {
  /** In assembly coordinates (Z up). */
  getPose: () => FullCameraPose | null;
  /** Missing target/distance fit what is visible. Any user orbit cancels. */
  flyTo: (pose: GuideCamera) => void;
}

/** Editor only: a drag of a highlighted part, moving where it starts. */
export interface GuideDrag {
  /** Unit, assembly frame: the way a drag goes without Shift. */
  axis: GuideVector;
  /** The way since the press, assembly mm. */
  to: (delta: GuideVector) => void;
  end: () => void;
}

export interface PlaybackSnapshot {
  /** `null`: no guide playback, the assembly shows as usual. */
  actionId: string | null;
  playing: boolean;
  speed: number;
  /** Component ids. */
  selected: readonly string[];
  /** Bought parts named under the pointer or focus, and by a press: place ids
   * or `item:<id>`. Marked in 3D. */
  hovered: readonly string[];
  pinned: readonly string[];
  /** Bumped each time an action is (re)started: the camera goes to its pose. */
  run: number;
  /** Shown instead of the saved guide (editor preview). */
  draft: FlatAction[] | null;
  /** The preview's bought items, to draw its places. */
  draftItems: ItemLike[] | null;
  /** The movements of the guide failed to load. */
  loadFailed: boolean;
}

const IDLE: PlaybackSnapshot = { actionId: null, playing: false, speed: 1, selected: [], hovered: [], pinned: [], run: 0, draft: null, draftItems: null, loadFailed: false };

const HOLD_S = 1.5;

export const SPEEDS: readonly number[] = [0.25, 0.5, 1, 1.5, 2];
const SPEED_KEY = "guide-speed";

/** The speed picked last, on this device. */
function savedSpeed(): number {
  try {
    const speed = Number(window.localStorage.getItem(SPEED_KEY));
    return SPEEDS.includes(speed) ? speed : 1;
  } catch {
    return 1;
  }
}

export function prefersReducedMotion(): boolean {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

const clamp = (n: number) => Math.min(1, Math.max(0, n));

export function createGuidePlayback(reduced: () => boolean = prefersReducedMotion) {
  let snapshot: PlaybackSnapshot = { ...IDLE, speed: savedSpeed() };
  let progress = 0;
  let last: number | null = null;
  /** Seconds an action's end has been held (reduced motion). */
  let held = 0;
  /** The action was picked by itself: playing stops at its end. */
  let once = false;
  let placerChanged: (() => void) | null = null;
  let onShow: (() => void) | null = null;
  let actions: FlatAction[] = [];
  let positions = new Map<string, number>();
  let retry: (() => void) | null = null;
  const listeners = new Set<() => void>();
  const progressListeners = new Set<(progress: number) => void>();

  function update(patch: Partial<PlaybackSnapshot>) {
    const next = { ...snapshot, ...patch };
    if ((Object.keys(patch) as (keyof PlaybackSnapshot)[]).every((k) => next[k] === snapshot[k])) return;
    if (next.playing !== snapshot.playing) last = null;
    snapshot = next;
    listeners.forEach((fn) => fn());
  }

  function move(next: number) {
    if (next === progress) return;
    progress = next;
    progressListeners.forEach((fn) => fn(progress));
  }

  /** Runs from the current progress. Reduced motion jumps to the action's end,
   * which `tick` holds before going on. */
  function run(patch: Partial<PlaybackSnapshot> = {}) {
    const jump = reduced();
    if (jump) move(1);
    last = null;
    held = 0;
    update({ ...patch, playing: true });
  }

  const position = () => positions.get(snapshot.actionId ?? "") ?? -1;

  /** The next one in the same step. */
  function following(): string | undefined {
    const at = position();
    const next = actions[at + 1];
    return at >= 0 && next?.step === actions[at].step ? next.action.id : undefined;
  }

  /** The first one of the current step. */
  function first(): string | undefined {
    const at = position();
    return at >= 0 ? actions[at - actions[at].inStep].action.id : undefined;
  }

  const playback = {
    /** Editor only: set while hardware is being placed. */
    placer: null as Placer | null,
    setPlacer(placer: Placer | null) {
      playback.placer = placer;
      placerChanged?.();
    },
    /** The scene's; told when `placer` changes. */
    onPlacer(fn: () => void) {
      placerChanged = fn;
      return () => void (placerChanged = null);
    },
    /** The scene's camera, `null` while it isn't on stage. */
    camera: null as CameraApi | null,
    /** `null` outside the editor, or for a part it won't move. */
    dragger: null as ((componentId: string) => GuideDrag | null) | null,
    setDragger(dragger: ((componentId: string) => GuideDrag | null) | null) {
      playback.dragger = dragger;
    },
    /** An action's camera owns the view: automatic refits stay out. */
    cameraOwned: false,
    setCameraOwned(owned: boolean) {
      playback.cameraOwned = owned;
    },
    setCamera(camera: CameraApi | null) {
      playback.camera = camera;
    },
    subscribe(fn: () => void) {
      listeners.add(fn);
      return () => void listeners.delete(fn);
    },
    getSnapshot: () => snapshot,
    getProgress: () => progress,
    onProgress(fn: (progress: number) => void) {
      progressListeners.add(fn);
      return () => void progressListeners.delete(fn);
    },
    /** The order playing runs through. */
    setActions(next: FlatAction[]) {
      actions = next;
      positions = new Map(next.map((a, i) => [a.action.id, i]));
    },
    /** Set while loading the movements has failed. */
    setRetry(fn: (() => void) | null) {
      retry = fn;
      update({ loadFailed: fn !== null });
    },
    retryLoad: () => retry?.(),
    /** Called by every `show`, `replay` and part selection. */
    setOnShow(fn: (() => void) | null) {
      onShow = fn;
    },
    /** Goes to an action and plays it (`play: false` holds at `progress`);
     * `only`: that action alone, without running on. */
    show(
      actionId: string,
      { play = true, progress: from = 0, only = false }: { play?: boolean; progress?: number; only?: boolean } = {},
    ) {
      once = only;
      onShow?.();
      move(clamp(from));
      const patch = { actionId, run: snapshot.run + 1 };
      if (play) run(patch);
      else update({ ...patch, playing: false });
    },
    replay() {
      if (snapshot.actionId !== null) playback.show(snapshot.actionId, { only: once });
    },
    /** Resumes. At an action's end it goes on; at the step's end it starts the
     * step again. */
    play() {
      if (snapshot.actionId === null) return;
      once = false;
      if (progress < 1) return run();
      playback.show(following() ?? first() ?? snapshot.actionId);
    },
    pause: () => update({ playing: false }),
    seek(to: number) {
      update({ playing: false });
      move(clamp(to));
    },
    /** Keeps the clock still (the camera is flying, parts are loading). */
    hold() {
      last = null;
    },
    /** One frame of playing, running on to the step's end; `now` in ms, `duration` in s at speed 1. */
    tick(now: number, duration: number) {
      if (!snapshot.playing) return;
      // The first frame only starts the clock. A stall moves 0.25 s at most.
      const dt = last === null ? 0 : Math.min(0.25, Math.max(0, now - last) / 1000);
      last = now;
      if (reduced()) {
        move(1);
        held += dt;
        // Asked here, not on show: the first one may still be fetching the guide.
        if (held < HOLD_S / snapshot.speed && following() && !once) return;
      } else {
        move(clamp(progress + (dt * snapshot.speed) / duration));
        if (progress < 1) return;
      }
      const next = once ? undefined : following();
      if (next) playback.show(next);
      else update({ playing: false });
    },
    setSpeed(speed: number) {
      try {
        window.localStorage.setItem(SPEED_KEY, String(speed));
      } catch {
        // Private mode: kept for this visit only.
      }
      update({ speed });
    },
    select(selected: readonly string[]) {
      if (selected.length) onShow?.();
      update({ selected, pinned: IDLE.pinned });
    },
    hover: (keys: readonly string[]) => update({ hovered: keys.length ? keys : IDLE.hovered }),
    /** Keeps them marked; again lets go. */
    pin(keys: readonly string[]) {
      const on = keys.join() !== snapshot.pinned.join();
      if (on) onShow?.();
      update({ pinned: on ? keys : IDLE.pinned, hovered: IDLE.hovered });
    },
    setDraft: (draft: FlatAction[] | null, draftItems: ItemLike[] | null = null) => update({ draft, draftItems }),
    /** Leaves guide playback. */
    stop() {
      move(0);
      update({ actionId: null, playing: false, selected: [], hovered: IDLE.hovered, pinned: IDLE.pinned });
    },
    getCameraPose: (): FullCameraPose | null => playback.camera?.getPose() ?? null,
    flyTo: (pose: GuideCamera) => playback.camera?.flyTo(pose),
  };
  return playback;
}

export type GuidePlayback = ReturnType<typeof createGuidePlayback>;
