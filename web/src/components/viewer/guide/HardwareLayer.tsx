/**
 * The bought parts of the action on stage, in assembly coordinates: one
 * instanced mesh per shape and look for those at rest, one per moving place.
 * Matrices are written when the action changes; playing only moves the groups
 * (`moveHardware`). Lazy chunk only.
 */
import { Suspense, useEffect, useLayoutEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { useThree } from "@react-three/fiber";
import { useGLTF } from "@react-three/drei";

import { PartErrorBoundary } from "@/components/viewer/GltfPart";
import { batchPieces, type Batch, type Look, type StagePlace } from "@/components/viewer/guide/hardware";
import { cadGeometry, HARDWARE, moveGroup, pieceRotation, ringGeometry, shapeGeometry, turning, type Moving } from "@/components/viewer/guide/hardwareGeometry";
import type { GuidePlayback } from "@/components/viewer/guide/playback";
import type { Shading } from "@/components/viewer/tools";

/** Fitted: darker than fitted parts, as in the pictures. */
const FITTED = "#5c6068";
const SELECTED = "#2563eb";

interface Appearance {
  accent: string;
  shading: Shading;
  plane: THREE.Plane | null;
}

function paint(material: THREE.MeshStandardMaterial, look: Look, { accent, shading, plane }: Appearance) {
  const lit = look === "selected" ? SELECTED : look === "new" ? accent : null;
  material.color.set(look === "fitted" ? FITTED : (lit ?? FITTED));
  material.emissive.set(lit ?? "#000000");
  material.emissiveIntensity = look === "selected" ? 0.6 : look === "new" ? 0.25 : 1;
  material.wireframe = shading === "wireframe";
  material.transparent = shading === "xray";
  material.opacity = shading === "xray" ? 0.35 : 1;
  material.depthWrite = shading !== "xray";
  material.clippingPlanes = plane ? [plane] : null;
  material.needsUpdate = true;
}

function Instances({
  geometry,
  batch,
  appearance,
  playback,
}: {
  geometry: THREE.BufferGeometry;
  batch: Batch;
  appearance: Appearance;
  playback: GuidePlayback;
}) {
  const invalidate = useThree((state) => state.invalidate);
  const { spins } = batch.hardware;
  // The mesh's own size: a part with only its file has no stated one.
  const { r, to } = useMemo(() => {
    geometry.computeBoundingBox();
    const { min, max } = geometry.boundingBox!;
    return { r: Math.max(max.x, -min.x, max.y, -min.y), to: max.z };
  }, [geometry]);
  const turn = useMemo(() => ({ value: 0 }), []);
  const material = useMemo(() => {
    const made = new THREE.MeshStandardMaterial({ metalness: 0.35, roughness: 0.5, side: THREE.DoubleSide });
    if (spins) turning(made, turn, r * 0.14);
    return made;
  }, [spins, turn, r]);
  useEffect(() => () => material.dispose(), [material]);
  useLayoutEffect(() => {
    paint(material, batch.look, appearance);
    invalidate();
  }, [material, batch.look, appearance, invalidate]);

  const count = batch.pieces.length;
  const ref = useRef<THREE.InstancedMesh>(null);
  const rings = useRef<THREE.InstancedMesh>(null);
  const named = batch.look === "selected";
  const ringMaterial = useMemo(
    () => new THREE.MeshBasicMaterial({ vertexColors: true, depthTest: false, transparent: true }),
    [],
  );
  useEffect(() => () => ringMaterial.dispose(), [ringMaterial]);

  // What the matrices are made of, so an unrelated render writes nothing.
  const written = batch.pieces
    .map((p) => `${p.place.id},${p.index},${p.place.at[p.index]},${p.place.axis},${p.place.turn},${p.offset}`)
    .join(";");
  const pieces = useRef(batch.pieces);
  useLayoutEffect(() => {
    pieces.current = batch.pieces;
  });
  useLayoutEffect(() => {
    const mesh = ref.current!;
    const matrix = new THREE.Matrix4();
    const rotation = new THREE.Quaternion();
    const position = new THREE.Vector3();
    const one = new THREE.Vector3(1, 1, 1);
    mesh.userData.places = pieces.current.map(({ place, index, offset }, i) => {
      const at = place.at[index];
      position.set(at[0] + offset[0], at[1] + offset[1], at[2] + offset[2]);
      mesh.setMatrixAt(i, matrix.compose(position, pieceRotation(place.axis, place.turn ?? 0, rotation), one));
      rings.current?.setMatrixAt(i, matrix);
      return place.id;
    });
    mesh.instanceMatrix.needsUpdate = true;
    mesh.computeBoundingSphere();
    if (rings.current) {
      rings.current.instanceMatrix.needsUpdate = true;
      rings.current.computeBoundingSphere();
    }
    invalidate();
  }, [geometry, material, count, named, written, invalidate]);

  const group = useRef<THREE.Group>(null);
  const path = batch.path;
  const axis = batch.pieces[0].place.axis;
  const data: Moving = { path, axis, turn: spins ? turn : null };
  useLayoutEffect(() => {
    const object = group.current!;
    object.position.set(0, 0, 0);
    moveGroup(object, playback.getProgress());
    invalidate();
  }, [path, turn, playback, invalidate]);

  return (
    <group ref={group} userData={data}>
      {/* `userData.places`: which place each instance is of, for picking. */}
      <instancedMesh ref={ref} args={[geometry, material, count]} />
      {named && (
        <instancedMesh
          ref={rings}
          args={[ringGeometry(Math.max(r * 1.6, 2.5), to), ringMaterial, count]}
          renderOrder={10}
          raycast={() => {}}
        />
      )}
    </group>
  );
}

function CadInstances(props: Omit<Parameters<typeof Instances>[0], "geometry">) {
  const { url, pose } = props.batch.hardware.cad!;
  const { scene } = useGLTF(url);
  return <Instances {...props} geometry={cadGeometry(scene, pose)} />;
}

/** The shape at once, the part's own file in its place when loaded. */
function BatchMesh(props: Omit<Parameters<typeof Instances>[0], "geometry">) {
  const { shape, cad } = props.batch.hardware;
  const geometry = shapeGeometry(shape);
  const drawn = geometry ? <Instances {...props} geometry={geometry} /> : null;
  if (!cad) return drawn;
  return (
    // A failed load is forgotten on leaving, so the next visit tries again.
    <PartErrorBoundary key={cad.url} onError={() => queueMicrotask(() => useGLTF.clear(cad.url))} fallback={drawn}>
      <Suspense fallback={drawn}>
        <CadInstances {...props} />
      </Suspense>
    </PartErrorBoundary>
  );
}

export function HardwareLayer({
  places,
  selected,
  playback,
  accent,
  shading,
  plane,
}: {
  places: StagePlace[];
  selected: ReadonlySet<string>;
  playback: GuidePlayback;
} & Appearance) {
  const invalidate = useThree((state) => state.invalidate);
  const batches = useMemo(() => batchPieces(places, selected), [places, selected]);
  const appearance = useMemo(() => ({ accent, shading, plane }), [accent, shading, plane]);
  useEffect(() => invalidate(), [batches, invalidate]);
  return (
    <group name={HARDWARE}>
      {batches.map((batch) => (
        // A new count is a new mesh.
        <BatchMesh key={batch.id} batch={batch} appearance={appearance} playback={playback} />
      ))}
    </group>
  );
}
