/** Inside the canvas: advances playback, moves the copies and flies the camera.
 * Frames come from the viewer's rAF driver, so it runs wherever the canvas is.
 * Lazy chunk only. */
import { useEffect, useLayoutEffect, useState } from "react";
import type * as THREE from "three";
import { useFrame, useThree } from "@react-three/fiber";
import { useBounds } from "@react-three/drei";

import type { AssemblySceneModel } from "@/components/viewer/assembly/useAssemblyView";
import { createGuideDriver } from "@/components/viewer/guide/driver";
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

  useEffect(() => {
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

  // Leaving the guide (or the scene) puts the copies home.
  useLayoutEffect(() => {
    const group = frame.current;
    if (!guided) return;
    return () => {
      for (const child of group?.children ?? []) child.position.set(0, 0, 0);
      driver.release();
      get().invalidate();
    };
  }, [guided, frame, driver, get]);

  return null;
}
