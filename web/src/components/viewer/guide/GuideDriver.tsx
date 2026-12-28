/** Inside the canvas: advances playback, moves the copies and flies the camera.
 * Frames come from the viewer's rAF driver, so it runs wherever the canvas is.
 * Lazy chunk only. */
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import * as THREE from "three";
import { useFrame, useThree } from "@react-three/fiber";
import { useBounds } from "@react-three/drei";

import type { AssemblySceneModel } from "@/components/viewer/assembly/useAssemblyView";
import { attachPartDrag } from "@/components/viewer/guide/dragStart";
import { createGuideDriver } from "@/components/viewer/guide/driver";
import { isShown } from "@/components/viewer/isShown";
import { attachPlacing } from "@/components/viewer/guide/placing";
import type { GuidePlayback } from "@/components/viewer/guide/playback";

export function GuideDriver({
  model,
  playback,
  frame,
}: {
  model: AssemblySceneModel;
  playback: GuidePlayback;
  /** The group in assembly coordinates; its children are named by instance id. */
  frame: React.RefObject<THREE.Group | null>;
}) {
  const guide = model.guide;
  const playing = guide?.playing;
  const run = guide?.run;
  const guided = guide !== undefined;
  const get = useThree((state) => state.get);
  const controls = useThree((state) => state.controls);
  const invalidate = useThree((state) => state.invalidate);
  const bounds = useBounds();
  const [driver] = useState(() => createGuideDriver(playback, get, frame));

  // First: the effects below read the latest model.
  useLayoutEffect(() => driver.update(model, bounds));
  useFrame(() => driver.frame());

  // Placed before the next frame, so nothing flashes at its old spot.
  useLayoutEffect(() => {
    driver.apply();
    invalidate();
  }, [driver, guide?.motions, playing, model.instances, model.box, invalidate]);

  useEffect(() => playback.onProgress(() => get().invalidate()), [playback, get]);

  // Before any frame can tick the new run.
  useLayoutEffect(() => {
    if (run !== undefined) driver.restart();
  }, [driver, run]);

  useEffect(() => {
    if (!controls) return;
    controls.addEventListener("start" as never, driver.release);
    return () => controls.removeEventListener("start" as never, driver.release);
  }, [controls, driver]);

  useEffect(() => {
    playback.setCamera(driver.camera);
    return () => {
      playback.setCamera(null);
      // A new canvas must fit for itself.
      playback.setCameraOwned(false);
    };
  }, [playback, driver]);

  // Editor: dragging a highlighted part. Its listeners run in the capture phase,
  // ahead of the picking below and the orbit controls.
  const latest = useRef(model);
  useLayoutEffect(() => {
    latest.current = model;
  });
  useEffect(() => attachPartDrag(get, frame, playback, () => latest.current), [get, frame, playback]);
  useEffect(() => attachPlacing(get, frame, playback, () => latest.current), [get, frame, playback]);

  // A click picks the part under it (not a drag). A listener rather than R3F
  // events, which would raycast on every pointer move.
  const gl = useThree((state) => state.gl);
  const componentOf = useRef(new Map<string, string>());
  useEffect(() => {
    componentOf.current = new Map(model.instances.map((i) => [String(i.id), i.componentId]));
  }, [model.instances]);
  useEffect(() => {
    const element = gl.domElement;
    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    let down: { x: number; y: number } | null = null;
    const onDown = (event: PointerEvent) => {
      down = event.button === 0 ? { x: event.clientX, y: event.clientY } : null;
    };
    const onUp = (event: PointerEvent) => {
      const from = down;
      down = null;
      const group = frame.current;
      if (!from || !group || Math.hypot(event.clientX - from.x, event.clientY - from.y) > 5) return;
      const rect = element.getBoundingClientRect();
      pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
      pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointer, get().camera);
      // Placing: a click is the editor's.
      if (playback.placer) return;
      const found = raycaster.intersectObjects(group.children, true).find((h) => isShown(h.object));
      let hit: THREE.Object3D | null = found?.object ?? null;
      while (hit && hit.parent !== group) hit = hit.parent;
      // A bought part names its place.
      const id: string | undefined =
        found?.instanceId !== undefined
          ? (found.object.userData.places as string[] | undefined)?.[found.instanceId]
          : hit
            ? componentOf.current.get(hit.name)
            : undefined;
      const { selected, pinned } = playback.getSnapshot();
      if (id !== undefined && !selected.includes(id)) playback.select([id]);
      else if (selected.length || pinned.length) playback.select([]);
    };
    element.addEventListener("pointerdown", onDown);
    element.addEventListener("pointerup", onUp);
    return () => {
      element.removeEventListener("pointerdown", onDown);
      element.removeEventListener("pointerup", onUp);
    };
  }, [gl, get, frame, playback]);

  // Leaving the guide (or the scene) puts the copies home.
  useLayoutEffect(() => {
    const group = frame.current;
    if (!guided) return;
    return () => {
      for (const child of group?.children ?? []) child.position.set(0, 0, 0);
      driver.leave();
      get().invalidate();
    };
  }, [guided, frame, driver, get]);

  return null;
}
