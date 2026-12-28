/** Meshes of bought parts, the same forms as `pipeline/hardware_mesh.py`. Lazy
 * chunk only. */
import * as THREE from "three";
import { mergeGeometries } from "three/examples/jsm/utils/BufferGeometryUtils.js";

import type { GuideVector, HardwareCadPose, HardwareShape, HardwareSolid } from "@/api/types";
import { samplePath } from "@/components/viewer/guide/guideMath";
import { turnAt } from "@/components/viewer/guide/hardware";
import { prefersReducedMotion } from "@/components/viewer/guide/playback";

/** Around a hexagon or square that has a round hole: corners included. */
const POLY_STEPS = 24;

type Lathe = Extract<HardwareSolid, { kind: "lathe" }>;

/** The outline turned about z. 6 sides have corners at 0 degrees, 4 at 45;
 * points up to `round` stay circular. */
function turned({ profile, sides, round }: Lathe): THREE.BufferGeometry {
  const steps = sides === 32 || round == null ? sides : POLY_STEPS;
  const start = sides === 4 ? Math.PI / 4 : 0;
  const ring = Array.from({ length: steps }, (_, j) => {
    const angle = start + (j * 2 * Math.PI) / steps;
    let scale = 1;
    if (sides !== 32 && steps !== sides) {
      const sector = (2 * Math.PI) / sides;
      scale = Math.cos(sector / 2) / Math.cos((((angle - start) % sector) + sector) % sector - sector / 2);
    }
    return { cos: Math.cos(angle), sin: Math.sin(angle), scale };
  });
  const points = profile.flatMap(([r, z]) =>
    ring.flatMap(({ cos, sin, scale }) => {
      const radius = round != null && r <= round + 1e-6 ? r : r * scale;
      return [radius * cos, radius * sin, z];
    }),
  );
  const faces: number[] = [];
  const n = profile.length;
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < steps; j++) {
      const a = i * steps + j;
      const b = i * steps + ((j + 1) % steps);
      const c = ((i + 1) % n) * steps + ((j + 1) % steps);
      const d = ((i + 1) % n) * steps + j;
      faces.push(a, b, c, a, c, d);
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(points, 3));
  geometry.setIndex(faces);
  return geometry;
}

/** Flat facets: a normal per face. */
function faceted(geometry: THREE.BufferGeometry): THREE.BufferGeometry {
  const out = geometry.index ? geometry.toNonIndexed() : geometry;
  out.computeVertexNormals();
  return out;
}

function solidGeometry(solid: HardwareSolid): THREE.BufferGeometry {
  if (solid.kind === "lathe") return turned(solid);
  const box = new THREE.BoxGeometry(...solid.size).translate(0, 0, solid.z);
  box.deleteAttribute("uv");
  box.deleteAttribute("normal");
  return box;
}

const shapes = new Map<string, THREE.BufferGeometry>();

/** One per shape, kept: a few dozen triangles each. A part without a shape (its
 * own file only) has nothing until the file is in. */
export function shapeGeometry(shape: HardwareShape | null): THREE.BufferGeometry | null {
  if (!shape) return null;
  const key = JSON.stringify(shape.solids);
  let geometry = shapes.get(key);
  if (!geometry) {
    const merged = mergeGeometries(shape.solids.map(solidGeometry))!;
    shapes.set(key, (geometry = faceted(merged)));
  }
  return geometry;
}

const files = new WeakMap<THREE.Object3D, Map<string, THREE.BufferGeometry>>();

/** A CAD file's GLB (its own axes and unit) turned into the shape's frame:
 * `rotation * (unit * p) + seat`. */
export function cadGeometry(scene: THREE.Object3D, pose: HardwareCadPose): THREE.BufferGeometry {
  const key = JSON.stringify(pose);
  let posed = files.get(scene);
  if (!posed) files.set(scene, (posed = new Map()));
  let geometry = posed.get(key);
  if (!geometry) {
    const meshes: THREE.BufferGeometry[] = [];
    scene.updateMatrixWorld(true);
    scene.traverse((child) => {
      const mesh = child as THREE.Mesh;
      if (!mesh.isMesh) return;
      const source = mesh.geometry.index ? mesh.geometry.toNonIndexed() : mesh.geometry.clone();
      const only = new THREE.BufferGeometry();
      only.setAttribute("position", source.getAttribute("position").clone());
      meshes.push(only.applyMatrix4(mesh.matrixWorld));
    });
    const unit = pose.unit === "inch" ? 25.4 : 1;
    const matrix = new THREE.Matrix4().compose(
      new THREE.Vector3(...pose.seat),
      new THREE.Quaternion(...pose.rotation).normalize(),
      new THREE.Vector3(unit, unit, unit),
    );
    posed.set(key, (geometry = faceted(mergeGeometries(meshes)!.applyMatrix4(matrix))));
  }
  return geometry;
}

const TURN = new THREE.Vector3(0, 0, 1);

/** Turns +z onto `axis` by the shortest arc (opposite: half a turn about y),
 * after `turn` degrees about z. The pictures do the same. */
export function pieceRotation(axis: GuideVector, turn = 0, out = new THREE.Quaternion()): THREE.Quaternion {
  const [x, y, z] = new THREE.Vector3(...axis).normalize().toArray();
  if (z < -1 + 1e-9) out.set(0, 1, 0, 0);
  else out.set(-y, x, 0, 1 + z).normalize();
  if (turn) out.multiply(new THREE.Quaternion().setFromAxisAngle(TURN, THREE.MathUtils.degToRad(turn)));
  return out;
}

const marks = new Map<string, THREE.BufferGeometry>();

/** A light ring in a dark one around a named piece: a shape, not only a colour.
 * Drawn over everything, so a part sunk in a hole is found too. */
export function ringGeometry(radius: number, z: number): THREE.BufferGeometry {
  const key = `${radius}|${z}`;
  let geometry = marks.get(key);
  if (!geometry) {
    const ring = (r: number, tube: number, shade: number) => {
      const torus = new THREE.TorusGeometry(r, tube, 6, 32);
      const colors = new Float32Array(torus.getAttribute("position").count * 3).fill(shade);
      torus.setAttribute("color", new THREE.BufferAttribute(colors, 3));
      return torus;
    };
    const merged = mergeGeometries([ring(radius, radius * 0.1, 1), ring(radius * 1.2, radius * 0.1, 0)])!;
    marks.set(key, (geometry = merged.translate(0, 0, z)));
  }
  return geometry;
}

/** The name of the group the bought parts are in. */
export const HARDWARE = "hardware";

const point: GuideVector = [0, 0, 0];

/** A moving batch's group: its path, and how its pieces are turned. */
export interface Moving {
  path: GuideVector[] | null;
  axis: GuideVector;
  /** The material's; absent for what has no thread. */
  turn: { value: number } | null;
}

export function moveGroup(group: THREE.Object3D, progress: number) {
  const { path, axis, turn } = group.userData as Moving;
  if (!path) return;
  const offset = samplePath(path, progress, point);
  group.position.set(...offset);
  if (turn) turn.value = prefersReducedMotion() ? 0 : turnAt(path, axis, offset);
}

/** A thread turns unseen on a round head: these carry a slot-like mark. Turned
 * in the shader, about the piece's own axis: no matrix writes. */
export function turning(material: THREE.Material, turn: { value: number }, mark: number) {
  material.onBeforeCompile = (shader) => {
    shader.uniforms.spin = turn;
    shader.uniforms.mark = { value: mark };
    const rotate = "mat2 turned = mat2(cos(spin), sin(spin), -sin(spin), cos(spin));";
    shader.vertexShader = `uniform float spin;\nvarying vec3 vPiece;\n${shader.vertexShader}`
      .replace("#include <beginnormal_vertex>", `#include <beginnormal_vertex>\n${rotate}\nobjectNormal.xy = turned * objectNormal.xy;`)
      .replace("#include <begin_vertex>", "#include <begin_vertex>\nvPiece = position;\ntransformed.xy = turned * transformed.xy;");
    shader.fragmentShader = `uniform float mark;\nvarying vec3 vPiece;\n${shader.fragmentShader}`.replace(
      "#include <color_fragment>",
      "#include <color_fragment>\nif (abs(vPiece.y) < mark && vPiece.x > 0.0) diffuseColor.rgb *= 0.25;",
    );
  };
  material.customProgramCacheKey = () => "hardware-turning";
}

/** One matrix per moving batch. */
export function moveHardware(layer: THREE.Object3D, progress: number) {
  for (const group of layer.children) moveGroup(group, progress);
}
