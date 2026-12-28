/**
 * Guide playback state, outside React: progress changes every frame and is read
 * straight off the store (scene, scrubber); everything else is a snapshot for
 * `useSyncExternalStore`. Nothing here is saved.
 */
import type { GuideCamera, GuideOut, GuideVector } from "@/api/types";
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

export interface PlaybackSnapshot {
  /** `null`: no guide playback, the assembly shows as usual. */
  actionId: string | null;
  playing: boolean;
  speed: number;
  /** Component ids. */
  selected: readonly string[];
  /** Bumped each time an action is (re)started: the camera goes to its pose. */
  run: number;
  /** Shown instead of the saved guide (editor preview). */
  draft: GuideOut | null;
}

const IDLE: PlaybackSnapshot = { actionId: null, playing: false, speed: 1, selected: [], run: 0, draft: null };

const HOLD_S = 1.5;

export function prefersReducedMotion(): boolean {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

const clamp = (n: number) => Math.min(1, Math.max(0, n));

export function createGuidePlayback(reduced: () => boolean = prefersReducedMotion) {
  let snapshot = IDLE;
  let progress = 0;
  let last: number | null = null;
  /** Seconds an action's end has been held (reduced motion). */
  let held = 0;
  let onShow: (() => void) | null = null;
  let actions: FlatAction[] = [];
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

  /** The actions of the step the current one is in. */
  function inStep(): FlatAction[] {
    const step = actions.find((a) => a.action.id === snapshot.actionId)?.step;
    return step ? actions.filter((a) => a.step === step) : [];
  }

  /** The next one in the same step. */
  function following(): string | undefined {
    const step = inStep();
    const at = step.findIndex((a) => a.action.id === snapshot.actionId);
    return step[at + 1]?.action.id;
  }

  const playback = {
    /** The scene's camera, `null` while it isn't on stage. */
    camera: null as CameraApi | null,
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
    },
    /** Called by every `show`, `replay` and part selection. */
    setOnShow(fn: (() => void) | null) {
      onShow = fn;
    },
    /** Goes to an action and plays it (`play: false` holds at `progress`). */
    show(actionId: string, { play = true, progress: from = 0 }: { play?: boolean; progress?: number } = {}) {
      onShow?.();
      move(clamp(from));
      const patch = { actionId, run: snapshot.run + 1 };
      if (play) run(patch);
      else update({ ...patch, playing: false });
    },
    replay() {
      if (snapshot.actionId !== null) playback.show(snapshot.actionId);
    },
    /** Resumes. At an action's end it goes on; at the step's end it starts the
     * step again. */
    play() {
      if (snapshot.actionId === null) return;
      if (progress < 1) return run();
      playback.show(following() ?? inStep()[0]?.action.id ?? snapshot.actionId);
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
        if (held < HOLD_S && following()) return;
      } else {
        move(clamp(progress + (dt * snapshot.speed) / duration));
        if (progress < 1) return;
      }
      const next = following();
      if (next) playback.show(next);
      else update({ playing: false });
    },
    setSpeed: (speed: number) => update({ speed }),
    select(selected: readonly string[]) {
      if (selected.length) onShow?.();
      update({ selected });
    },
    setDraft: (draft: GuideOut | null) => update({ draft }),
    /** Leaves guide playback. */
    stop() {
      move(0);
      update({ actionId: null, playing: false, selected: [] });
    },
    getCameraPose: (): FullCameraPose | null => playback.camera?.getPose() ?? null,
    flyTo: (pose: GuideCamera) => playback.camera?.flyTo(pose),
  };
  return playback;
}

export type GuidePlayback = ReturnType<typeof createGuidePlayback>;
