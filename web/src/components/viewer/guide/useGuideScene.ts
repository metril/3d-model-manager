/** The assembly view state with guide playback laid over it: which copies show,
 * and what the scene needs to move and tint them. */
import { useLayoutEffect, useMemo, useState } from "react";

import type { GuideCamera } from "@/api/types";
import type { AssemblyViewState } from "@/components/viewer/assembly/useAssemblyView";
import {
  actionDuration,
  actionFrame,
  type ActionFrame,
  visibleBoxes,
  type FlatAction,
  type PlacementMotion,
} from "@/components/viewer/guide/guideMath";
import {
  pieceBoxes,
  withSlides,
  type DrawnHardware,
  type StagePlace,
} from "@/components/viewer/guide/hardware";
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
  boxes: Box[];
  /** Bought parts shown during the action. */
  hardware: StagePlace[];
}

const NO_KIT: ReadonlyMap<string, DrawnHardware> = new Map();

export function useGuideScene(
  assembly: AssemblyViewState | null,
  given: FlatAction[],
  playback: GuidePlayback,
  { actionId, playing, run, selected, hovered, pinned }: PlaybackSnapshot,
  kit: ReadonlyMap<string, DrawnHardware> = NO_KIT,
): AssemblyViewState | null {
  const actions = useMemo(() => withSlides(given, kit), [given, kit]);
  const places = useMemo(
    () => actions.flatMap((a) => a.action.places ?? []).map((place) => ({ place, hardware: kit.get(place.item)! })),
    [actions, kit],
  );
  // Layout effect: set before a frame of the new scene can ask what follows.
  useLayoutEffect(() => playback.setActions(actions), [playback, actions]);
  const positions = useMemo(() => new Map(actions.map((a, i) => [a.action.id, i])), [actions]);
  const wanted = actionId === null ? -1 : (positions.get(actionId) ?? -1);
  // While an action's movements load, the last one stays on stage, finished.
  const waiting = actions[wanted]?.pending === true;
  const [last, setLast] = useState({ actionId: null as string | null, run: 0 });
  if (wanted >= 0 && !waiting && (last.actionId !== actionId || last.run !== run)) setLast({ actionId, run });
  const index = waiting ? (positions.get(last.actionId ?? "") ?? -1) : wanted;
  const components = assembly?.doc.components;
  const frame = useMemo(() => {
    // Nothing to hold yet: the assembly as it is.
    if (!components || index < 0) return waiting ? (new Map() as ActionFrame) : null;
    const next = actionFrame(components, actions, index);
    if (waiting)
      for (const slots of next.values()) for (const slot of slots) slot.path = slot.path.slice(-1);
    return next;
  }, [components, actions, index, waiting]);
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

  const hardware = useMemo(
    () =>
      frame
        ? places.flatMap(({ place, hardware }) => {
            const motions = frame.get(place.id);
            return motions?.some((m) => m.phase !== "hidden") ? { place, hardware, motions } : [];
          })
        : [],
    [frame, places],
  );

  const camera = index >= 0 ? (actions[index].action.camera ?? null) : null;
  const scene = useMemo(() => {
    if (!model) return null;
    const named = new Set([...hovered, ...pinned]);
    const places = named.size
      ? hardware.flatMap(({ place }) => (named.has(place.id) || named.has(`item:${place.item}`) ? place.id : []))
      : [];
    const marked =
      selected.length || places.length ? new Set([...model.selected, ...selected, ...places]) : model.selected;
    // Camera and selection work with or without a guide on stage.
    if (!frame) return { ...model, selected: marked, playback };
    const guide: GuideScene = {
      actions,
      playing: playing && !waiting,
      // The driver ticks and flies only for the run playback is on.
      run: waiting ? last.run : run,
      camera,
      motions,
      duration: actionDuration(frame),
      boxes: [...visibleBoxes(model.instances, model.shift, frame), ...pieceBoxes(hardware)],
      hardware,
    };
    return { ...model, selected: marked, playback, guide };
  }, [frame, model, playback, actions, playing, run, camera, motions, selected, hovered, pinned, waiting, last.run, hardware]);

  if (!assembly || !scene) return assembly;
  return { ...assembly, parts: parts ?? assembly.parts, scene };
}
