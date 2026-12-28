import type * as THREE from "three";

/** Visible along the whole parent chain: the raycaster hits hidden objects too. */
export function isShown(object: THREE.Object3D | null): boolean {
  for (let o = object; o; o = o.parent) if (!o.visible) return false;
  return true;
}
