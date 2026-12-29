/** The lines along a mesh's edges, as positions. Shared by the worker and the
 * fallback without one. */
import * as THREE from "three";

export const EDGE_ANGLE = 30;

export function edgeLines(positions: Float32Array, index: Uint32Array | null): Float32Array {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  if (index) geometry.setIndex(new THREE.BufferAttribute(index, 1));
  const edges = new THREE.EdgesGeometry(geometry, EDGE_ANGLE);
  const lines = edges.getAttribute("position").array as Float32Array;
  geometry.dispose();
  edges.dispose();
  return lines;
}
