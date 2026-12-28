/** Editor only: dragging a highlighted copy moves where it starts, along its
 * direction, or freely in the screen's plane with Shift. A press on such a copy
 * never reaches the orbit controls; any other press does. Lazy chunk only. */
import * as THREE from "three";
import type { RootState } from "@react-three/fiber";

import type { GuideVector } from "@/api/types";
import type { AssemblySceneModel } from "@/components/viewer/assembly/useAssemblyView";
import type { GuideDrag, GuidePlayback } from "@/components/viewer/guide/playback";
import { isShown } from "@/components/viewer/isShown";

interface Active {
  drag: GuideDrag;
  pointer: number;
  x: number;
  y: number;
  grab: THREE.Vector3;
  moving: boolean;
}

export function attachPartDrag(
  get: () => RootState,
  frame: { readonly current: THREE.Group | null },
  playback: GuidePlayback,
  model: () => AssemblySceneModel,
): () => void {
  const element = get().gl.domElement;
  const raycaster = new THREE.Raycaster();
  let active: Active | null = null;

  function ray(x: number, y: number) {
    const rect = element.getBoundingClientRect();
    const ndc = new THREE.Vector2(((x - rect.left) / rect.width) * 2 - 1, -((y - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(ndc, get().camera);
    return raycaster;
  }

  /** Canvas pixels of a world point. */
  function screen(point: THREE.Vector3) {
    const { width, height } = element.getBoundingClientRect();
    const p = point.clone().project(get().camera);
    return new THREE.Vector2((p.x * width) / 2, (-p.y * height) / 2);
  }

  /** The pointer's way since the press, in assembly mm. */
  function delta(state: Active, event: PointerEvent): GuideVector {
    const matrix = frame.current!.matrixWorld;
    const inverse = matrix.clone().invert();
    const { camera } = get();
    if (event.shiftKey) {
      const plane = new THREE.Plane().setFromNormalAndCoplanarPoint(camera.getWorldDirection(new THREE.Vector3()), state.grab);
      const from = ray(state.x, state.y).ray.intersectPlane(plane, new THREE.Vector3());
      const to = ray(event.clientX, event.clientY).ray.intersectPlane(plane, new THREE.Vector3());
      if (!from || !to) return [0, 0, 0];
      const d = to.applyMatrix4(inverse).sub(from.applyMatrix4(inverse));
      return [d.x, d.y, d.z];
    }
    // Pixels per mm along the axis, and across the screen for comparison.
    const length = 100 * matrix.getMaxScaleOnAxis();
    const here = screen(state.grab);
    const along = (direction: THREE.Vector3) =>
      screen(state.grab.clone().addScaledVector(direction, length)).sub(here).divideScalar(100);
    const axis = new THREE.Vector3(...state.drag.axis);
    const v = along(axis.clone().transformDirection(matrix));
    const flat = along(new THREE.Vector3(1, 0, 0).applyQuaternion(camera.quaternion)).length() || 1;
    const move = new THREE.Vector2(event.clientX - state.x, event.clientY - state.y);
    // An axis pointing at the camera barely shows: up and down then drives it.
    const t = v.length() > flat * 0.2 ? move.dot(v) / v.lengthSq() : -move.y / flat;
    return [axis.x * t, axis.y * t, axis.z * t];
  }

  function down(event: PointerEvent) {
    const group = frame.current;
    if (active || event.button !== 0 || !playback.dragger || playback.placer || !group) return;
    const hit = ray(event.clientX, event.clientY)
      .intersectObjects(group.children, true)
      .find((h) => isShown(h.object));
    let node: THREE.Object3D | null = hit?.object ?? null;
    while (node && node.parent !== group) node = node.parent;
    const current = model();
    let target: string | undefined;
    if (hit?.instanceId !== undefined) {
      // A bought part, while it is being fitted.
      const id = (hit.object.userData.places as string[] | undefined)?.[hit.instanceId];
      const shown = current.guide?.hardware.find((h) => h.place.id === id);
      if (shown?.motions.some((m) => m.phase === "new")) target = id;
    } else {
      const instance = node && current.instances.find((i) => String(i.id) === node!.name);
      if (instance && current.guide?.motions.get(instance.id)?.phase === "new") target = instance.componentId;
    }
    if (!hit || !target) return;
    const drag = playback.dragger(target);
    if (!drag) return;
    // Before the orbit controls, which would turn the view.
    event.stopImmediatePropagation();
    event.preventDefault();
    element.setPointerCapture?.(event.pointerId);
    element.style.cursor = "grabbing";
    active = { drag, pointer: event.pointerId, x: event.clientX, y: event.clientY, grab: hit.point, moving: false };
  }

  function move(event: PointerEvent) {
    if (!active || event.pointerId !== active.pointer) return;
    event.stopImmediatePropagation();
    if (!active.moving && Math.hypot(event.clientX - active.x, event.clientY - active.y) < 4) return;
    if (!active.moving) playback.seek(0);
    active.moving = true;
    active.drag.to(delta(active, event));
    get().invalidate();
  }

  function up(event: PointerEvent) {
    if (!active || event.pointerId !== active.pointer) return;
    event.stopImmediatePropagation();
    active.drag.end();
    active = null;
    element.style.cursor = "";
  }

  const events = [
    ["pointerdown", down],
    ["pointermove", move],
    ["pointerup", up],
    ["pointercancel", up],
  ] as const;
  for (const [type, fn] of events) element.addEventListener(type, fn, { capture: true });
  return () => {
    for (const [type, fn] of events) element.removeEventListener(type, fn, { capture: true });
  };
}
