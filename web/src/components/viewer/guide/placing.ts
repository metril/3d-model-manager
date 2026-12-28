/** Editor only: placing bought parts. A ghost follows the pointer, snaps to a
 * found hole, else sits on the surface under it; a click places it. Found holes
 * are ringed. Lazy chunk only. */
import * as THREE from "three";
import type { RootState } from "@react-three/fiber";

import type { AssemblyHole, GuideVector } from "@/api/types";
import type { AssemblySceneModel } from "@/components/viewer/assembly/useAssemblyView";
import { accentColor } from "@/components/viewer/guide/accent";
import type { DrawnHardware } from "@/components/viewer/guide/hardware";
import { HARDWARE, pieceRotation, shapeGeometry } from "@/components/viewer/guide/hardwareGeometry";
import type { GuidePlayback } from "@/components/viewer/guide/playback";
import { isShown } from "@/components/viewer/isShown";

/** Where a piece goes: its seat and the way out. */
export interface Spot {
  at: GuideVector;
  axis: GuideVector;
}

export interface Placer {
  hardware: DrawnHardware;
  holes: AssemblyHole[];
  /** Where a click on this hole seats the piece (side and depth). */
  seat: (hole: AssemblyHole) => Spot;
  /** The hole chosen with the keyboard: the ghost waits there. */
  cursor: AssemblyHole | null;
  place: (spot: Spot, hole: AssemblyHole | null) => void;
}

/** Screen pixels around a mouth that snap to it. */
const SNAP_PX = 12;
/** A surface this far in front of a mouth hides it, mm. */
const HIDDEN_MM = 0.6;

export function attachPlacing(
  get: () => RootState,
  frame: { readonly current: THREE.Group | null },
  playback: GuidePlayback,
  model: () => AssemblySceneModel,
): () => void {
  const element = get().gl.domElement;
  const raycaster = new THREE.Raycaster();
  const ghost = new THREE.Mesh(
    new THREE.BufferGeometry(),
    new THREE.MeshStandardMaterial({ transparent: true, opacity: 0.6, depthWrite: false, side: THREE.DoubleSide }),
  );
  ghost.userData.ghost = true;
  const ring = new THREE.TorusGeometry(1, 0.12, 6, 24);
  const ringMaterial = new THREE.MeshBasicMaterial({ transparent: true, opacity: 0.85 });
  let rings: THREE.InstancedMesh | null = null;
  let ringed: AssemblyHole[] | null = null;
  let pointer: { x: number; y: number } | null = null;
  let down: { x: number; y: number } | null = null;

  /** The way a hole's part rests off its assembled place in this action; `null`: not shown. */
  function offsets() {
    const { instances, guide } = model();
    const out = new Map<string, GuideVector | null>();
    for (const i of instances) {
      const motion = guide?.motions.get(i.id);
      out.set(`${i.componentId}|${i.index}`, motion?.phase === "hidden" ? null : (motion?.path.at(-1) ?? [0, 0, 0]));
    }
    return (hole: AssemblyHole) => out.get(`${hole.component}|${hole.placement}`);
  }

  function world(point: GuideVector, offset: GuideVector, out: THREE.Vector3) {
    return out.set(point[0] + offset[0], point[1] + offset[1], point[2] + offset[2]).applyMatrix4(frame.current!.matrixWorld);
  }

  function ray(x: number, y: number) {
    const rect = element.getBoundingClientRect();
    const ndc = new THREE.Vector2(((x - rect.left) / rect.width) * 2 - 1, -((y - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(ndc, get().camera);
    return raycaster;
  }

  /** The nearest part surface under the pointer. */
  function surface(x: number, y: number) {
    const group = frame.current!;
    // Parts only: a bought part is not something to place on.
    const parts = group.children.filter((child) => child !== ghost && child !== rings && child.name !== HARDWARE);
    return ray(x, y)
      .intersectObjects(parts, true)
      .find((h) => isShown(h.object));
  }

  /** The hole whose mouth is under the pointer and can be seen. */
  function holeAt(x: number, y: number, hit: THREE.Intersection | undefined): AssemblyHole | null {
    const placer = playback.placer!;
    const rect = element.getBoundingClientRect();
    const { camera } = get();
    const offset = offsets();
    const mouth = new THREE.Vector3();
    const projected = new THREE.Vector3();
    const out = new THREE.Vector3();
    const view = new THREE.Vector3();
    const scale = frame.current!.matrixWorld.getMaxScaleOnAxis();
    const reachable = hit ? hit.distance + HIDDEN_MM * scale : Infinity;
    let best: AssemblyHole | null = null;
    let bestDistance = Infinity;
    for (const hole of placer.holes) {
      const moved = offset(hole);
      if (!moved) continue;
      world(hole.at, moved, mouth);
      out.set(...hole.axis).transformDirection(frame.current!.matrixWorld);
      camera.getWorldDirection(view);
      // Only mouths that face the camera.
      if (out.dot(view) > -0.05) continue;
      projected.copy(mouth).project(camera);
      const dx = rect.left + ((projected.x + 1) / 2) * rect.width - x;
      const dy = rect.top + ((1 - projected.y) / 2) * rect.height - y;
      const distance = Math.hypot(dx, dy);
      if (distance > SNAP_PX || distance >= bestDistance) continue;
      // Behind another surface: over the mouth itself the ray goes down the hole.
      const radius = (hole.d / 2) * scale;
      if (mouth.distanceTo(raycaster.ray.origin) > reachable + radius) continue;
      best = hole;
      bestDistance = distance;
    }
    return best;
  }

  function spotAt(x: number, y: number): { spot: Spot; hole: AssemblyHole | null } | null {
    const hit = surface(x, y);
    const hole = holeAt(x, y, hit);
    if (hole) return { spot: playback.placer!.seat(hole), hole };
    if (!hit?.face) return null;
    const inverse = frame.current!.matrixWorld.clone().invert();
    const at = hit.point.clone().applyMatrix4(inverse);
    const normal = hit.face.normal.clone().transformDirection(hit.object.matrixWorld);
    // Towards the person, whatever the triangle's winding.
    if (normal.dot(raycaster.ray.direction) > 0) normal.negate();
    normal.transformDirection(inverse);
    const round = (v: THREE.Vector3, digits: number) =>
      v.toArray().map((n) => Math.round(n * digits) / digits + 0) as GuideVector;
    return { spot: { at: round(at, 100), axis: round(normal, 10000) }, hole: null };
  }

  function show(spot: Spot | null) {
    ghost.visible = spot !== null;
    if (spot) {
      ghost.position.set(...spot.at);
      pieceRotation(spot.axis, 0, ghost.quaternion);
    }
    get().invalidate();
  }

  function ringHoles() {
    const placer = playback.placer;
    const group = frame.current;
    if (!group) return;
    if (rings && (!placer || ringed !== placer.holes)) {
      group.remove(rings);
      rings.dispose();
      rings = null;
    }
    ringed = placer?.holes ?? null;
    if (!placer?.holes.length) return;
    if (!rings) {
      rings = new THREE.InstancedMesh(ring, ringMaterial, placer.holes.length);
      rings.raycast = () => {};
      group.add(rings);
    }
    const offset = offsets();
    const matrix = new THREE.Matrix4();
    const rotation = new THREE.Quaternion();
    const position = new THREE.Vector3();
    const size = new THREE.Vector3();
    placer.holes.forEach((hole, i) => {
      const moved = offset(hole);
      if (moved) position.set(hole.at[0] + moved[0], hole.at[1] + moved[1], hole.at[2] + moved[2]);
      size.setScalar(moved ? hole.d / 2 : 0);
      rings!.setMatrixAt(i, matrix.compose(position, pieceRotation(hole.axis, 0, rotation), size));
    });
    rings.instanceMatrix.needsUpdate = true;
    rings.computeBoundingSphere();
  }

  function sync() {
    const placer = playback.placer;
    const group = frame.current;
    if (!group) return;
    if (!placer) {
      group.remove(ghost);
      ringHoles();
      element.style.cursor = "";
      get().invalidate();
      return;
    }
    const accent = accentColor(element, "#2563eb");
    ghost.material.color.set(accent);
    ringMaterial.color.set(accent);
    // Without a shape (its own file only) a pin marks the spot.
    ghost.geometry = shapeGeometry(placer.hardware.shape) ?? new THREE.CylinderGeometry(2, 2, 8).rotateX(Math.PI / 2);
    if (ghost.parent !== group) group.add(ghost);
    element.style.cursor = "crosshair";
    ringHoles();
    if (placer.cursor) show(placer.seat(placer.cursor));
    else show(pointer ? (spotAt(pointer.x, pointer.y)?.spot ?? null) : null);
  }

  function move(event: PointerEvent) {
    if (!playback.placer || event.buttons || !frame.current) return;
    pointer = { x: event.clientX, y: event.clientY };
    show(spotAt(pointer.x, pointer.y)?.spot ?? null);
  }

  function press(event: PointerEvent) {
    down = event.button === 0 ? { x: event.clientX, y: event.clientY } : null;
  }

  function release(event: PointerEvent) {
    const from = down;
    down = null;
    // A drag turns the view.
    if (!playback.placer || !from || Math.hypot(event.clientX - from.x, event.clientY - from.y) > 5) return;
    const found = spotAt(event.clientX, event.clientY);
    if (found) playback.placer.place(found.spot, found.hole);
  }

  const events = [
    ["pointermove", move],
    ["pointerdown", press],
    ["pointerup", release],
  ] as const;
  for (const [type, fn] of events) element.addEventListener(type, fn);
  const off = playback.onPlacer(sync);
  sync();
  return () => {
    off();
    for (const [type, fn] of events) element.removeEventListener(type, fn);
    frame.current?.remove(ghost);
    if (rings) frame.current?.remove(rings);
    rings?.dispose();
    ring.dispose();
    ringMaterial.dispose();
    ghost.material.dispose();
    element.style.cursor = "";
  };
}
