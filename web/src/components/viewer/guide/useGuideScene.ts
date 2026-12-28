/** The assembly view state with guide playback laid over it: which copies show,
 * and what the scene needs to move and tint them. */
import { useLayoutEffect, useMemo } from "react";

import type { GuideCamera } from "@/api/types";
import type { AssemblyViewState } from "@/components/viewer/assembly/useAssemblyView";
import {
  actionDuration,
  actionFrame,
  visibleBounds,
  type FlatAction,
  type PlacementMotion,
} from "@/components/viewer/guide/guideMath";
import type { GuidePlayback, PlaybackSnapshot } from "@/components/viewer/guide/playback";
import type { Box } from "@/components/viewer/assembly/assemblyMath";

export interface GuideScene {
  actions: FlatAction[];
  playing: boolean;
  run: number;
  camera: GuideCamera | null;
  /** Per instance id. */
  motions: ReadonlyMap<number, PlacementMotion>;
  duration: number;
  /** Of what shows, in assembly coordinates. */
  bounds: Box | null;
}

export function useGuideScene(
  assembly: AssemblyViewState | null,
  actions: FlatAction[],
  playback: GuidePlayback,
  { actionId, playing, run, selected }: PlaybackSnapshot,
): AssemblyViewState | null {
  // Layout effect: set before a frame of the new scene can ask what follows.
  useLayoutEffect(() => playback.setActions(actions), [playback, actions]);
  const index = actions.findIndex((a) => a.action.id === actionId);
  const components = assembly?.doc.components;
  const frame = useMemo(
    () => (components && index >= 0 ? actionFrame(components, actions, index) : null),
    [components, actions, index],
  );
  const model = assembly?.scene;
  const motions = useMemo(() => {
    const map = new Map<number, PlacementMotion>();
    if (frame && model) {
      for (const i of model.instances) {
        const motion = frame.get(i.componentId)?.[i.index];
        if (motion) map.set(i.id, motion);
      }
    }
    return map;
  }, [frame, model]);

  const hidden = assembly?.hidden;
  const parts = useMemo(() => {
    if (!frame || !hidden || !model) return null;
    return model.instances.map((i) => {
      const visible = !hidden.has(i.componentId) && motions.get(i.id)?.phase !== "hidden";
      return { id: i.id, url: i.url, visible };
    });
  }, [frame, hidden, model, motions]);

  const camera = index >= 0 ? (actions[index].action.camera ?? null) : null;
  const scene = useMemo(() => {
    if (!model) return null;
    const marked = selected.length ? new Set([...model.selected, ...selected]) : model.selected;
    // Camera and selection work with or without a guide on stage.
    if (!frame) return { ...model, selected: marked, playback };
    const guide: GuideScene = {
      actions,
      playing,
      run,
      camera,
      motions,
      duration: actionDuration(frame),
      bounds: visibleBounds(model.instances, model.shift, frame),
    };
    return { ...model, selected: marked, playback, guide };
  }, [frame, model, playback, actions, playing, run, camera, motions, selected]);

  if (!assembly || !scene) return assembly;
  return { ...assembly, parts: parts ?? assembly.parts, scene };
}
