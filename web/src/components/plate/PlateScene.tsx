/**
 * R3F scene for the plate editor (lazy-loaded by `PlateEditorDialog`). Z-up in
 * millimetres, bed corner at the origin: GLB derivatives are mm but glTF Y-up, so
 * each part first gets a +90 degree X rotation back to the Z-up source frame. Each part is
 * wrapped so its footprint centre / bottom sits at the group origin, matching
 * the server pose contract T(x,y,0)·Rz·S·T(-cx,-cy,-zmin)·O, where O is the
 * item's orient quaternion (applied to the mesh first, so the footprint and
 * bottom are measured on the rotated mesh).
 */
import { memo, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Canvas, useThree, type ThreeEvent } from "@react-three/fiber";
import { OrbitControls, TransformControls, useGLTF } from "@react-three/drei";
import * as THREE from "three";

import { coplanarTriangles, trianglePositions } from "@/components/plate/faceRegion";
import { Y_UP_TO_Z_UP_QUAT, type Vec3 } from "@/components/plate/orient";
import { partKey, type PlateItem } from "@/components/plate/poseStore";

export type PlateMode = "translate" | "rotate" | "scale";

export interface ScenePart {
  /** `partKey` of the file / split-3MF object. */
  key: string;
  url: string;
  color: string;
}

interface Bed {
  x_mm: number;
  y_mm: number;
  height: number | null;
}

const HIGHLIGHT = "#facc15";

function PartMesh({
  url,
  tint,
  orient,
  faceMode,
  onDims,
  onFace,
}: {
  url: string;
  tint: string | null;
  orient: PlateItem["orient"];
  faceMode: boolean;
  onDims: (dims: { w_mm: number; d_mm: number; h_mm: number }) => void;
  onFace: (worldNormal: Vec3) => void;
}) {
  const gltf = useGLTF(url);
  const invalidate = useThree((st) => st.invalidate);
  const [qx, qy, qz, qw] = orient;
  const { object, offset, size } = useMemo(() => {
    const clone = gltf.scene.clone(true);
    clone.traverse((o) => {
      const mesh = o as THREE.Mesh;
      if (mesh.isMesh) mesh.material = (mesh.material as THREE.Material).clone();
    });
    // GLBs are glTF Y-up: rotate back to the Z-up source frame the server works
    // in, then orient, then measure the rotated vertices (precise) for the drop-to-bed offset.
    const fix = new THREE.Group();
    fix.quaternion.set(...Y_UP_TO_Z_UP_QUAT);
    fix.add(clone);
    const wrapper = new THREE.Group();
    wrapper.add(fix);
    wrapper.quaternion.set(qx, qy, qz, qw);
    wrapper.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(wrapper, true);
    const offset = new THREE.Vector3(-(box.min.x + box.max.x) / 2, -(box.min.y + box.max.y) / 2, -box.min.z);
    return { object: wrapper, offset, size: box.getSize(new THREE.Vector3()) };
  }, [gltf, qx, qy, qz, qw]);

  useLayoutEffect(() => {
    onDims({ w_mm: size.x, d_mm: size.y, h_mm: size.z });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [size]);

  useLayoutEffect(() => {
    object.traverse((o) => {
      const mesh = o as THREE.Mesh;
      if (!mesh.isMesh) return;
      const mat = mesh.material as THREE.MeshStandardMaterial;
      if (mat.color) mat.emissive?.set(tint ?? "#000000");
      if (mat.emissive) mat.emissiveIntensity = tint ? 0.55 : 0;
    });
  }, [object, tint]);

  // Place-on-face hover: highlight the flat region under the pointer.
  const overlay = useRef<{ mesh: THREE.Mesh; host: THREE.Mesh; tris: Set<number> } | null>(null);
  const clearOverlay = useCallback(() => {
    const o = overlay.current;
    if (!o) return;
    o.host.remove(o.mesh);
    o.mesh.geometry.dispose();
    (o.mesh.material as THREE.Material).dispose();
    overlay.current = null;
    invalidate();
  }, [invalidate]);
  useEffect(() => (faceMode ? undefined : clearOverlay()), [faceMode, clearOverlay]);
  useEffect(() => clearOverlay, [object, clearOverlay]);
  // The clone owns its materials (shared geometry stays with the GLTF cache).
  useEffect(
    () => () => {
      object.traverse((o) => {
        const mesh = o as THREE.Mesh;
        if (mesh.isMesh) (mesh.material as THREE.Material).dispose();
      });
    },
    [object],
  );

  const hit = (e: ThreeEvent<PointerEvent | MouseEvent>) => {
    const mesh = e.object as THREE.Mesh;
    return mesh.isMesh && e.face && e.faceIndex != null ? mesh : null;
  };

  return (
    <primitive
      object={object}
      position={offset}
      onPointerMove={(e: ThreeEvent<PointerEvent>) => {
        if (!faceMode) return;
        const mesh = hit(e);
        if (!mesh) return;
        e.stopPropagation();
        const current = overlay.current;
        if (current && current.host === mesh && current.tris.has(e.faceIndex!)) return;
        clearOverlay();
        const tris = coplanarTriangles(mesh.geometry, e.faceIndex!);
        const geo = new THREE.BufferGeometry();
        geo.setAttribute("position", new THREE.BufferAttribute(trianglePositions(mesh.geometry, tris), 3));
        const highlight = new THREE.Mesh(
          geo,
          new THREE.MeshBasicMaterial({
            color: HIGHLIGHT,
            transparent: true,
            opacity: 0.65,
            depthWrite: false,
            side: THREE.DoubleSide,
            polygonOffset: true,
            polygonOffsetFactor: -2,
            polygonOffsetUnits: -2,
          }),
        );
        highlight.raycast = () => {};
        mesh.add(highlight);
        overlay.current = { mesh: highlight, host: mesh, tris: new Set(tris) };
        invalidate();
      }}
      onPointerOut={() => faceMode && clearOverlay()}
      onClick={(e: ThreeEvent<MouseEvent>) => {
        if (!faceMode) return;
        const mesh = hit(e);
        if (!mesh) return;
        e.stopPropagation();
        clearOverlay();
        const n = e.face!.normal.clone().transformDirection(mesh.matrixWorld);
        onFace([n.x, n.y, n.z]);
      }}
    />
  );
}

function FaceCursor({ active }: { active: boolean }) {
  const get = useThree((s) => s.get);
  useEffect(() => {
    const el = get().gl.domElement;
    el.style.cursor = active ? "crosshair" : "";
    return () => {
      el.style.cursor = "";
    };
  }, [get, active]);
  return null;
}

const PlatePart = memo(function PlatePart({
  item,
  part,
  selected,
  fits,
  mode,
  freeRotate,
  faceMode,
  onSelect,
  onDims,
  onFace,
  onBegin,
  onChange,
  onOrbitLock,
}: {
  item: PlateItem;
  part: ScenePart;
  selected: boolean;
  fits: boolean;
  mode: PlateMode;
  freeRotate: boolean;
  faceMode: boolean;
  onSelect: (uid: string) => void;
  onDims: (uid: string, dims: { w_mm: number; d_mm: number; h_mm: number }) => void;
  onFace: (uid: string, worldNormal: Vec3) => void;
  onBegin: () => void;
  onChange: (uid: string, fields: { x_mm: number; y_mm: number; rot_z_deg: number; scale: number }) => void;
  onOrbitLock: (locked: boolean) => void;
}) {
  const [obj, setObj] = useState<THREE.Group | null>(null);
  const groupRef = useRef<THREE.Group | null>(null);
  const setGroup = useCallback((g: THREE.Group | null) => {
    groupRef.current = g;
    setObj(g);
  }, []);
  const tint = fits ? (selected ? part.color : null) : "#ef4444";

  return (
    <>
      <group
        ref={setGroup}
        position={[item.x_mm, item.y_mm, 0]}
        rotation={[0, 0, (item.rot_z_deg * Math.PI) / 180]}
        scale={item.scale}
        onClick={(e: ThreeEvent<MouseEvent>) => {
          e.stopPropagation();
          if (!faceMode) onSelect(item.uid);
        }}
      >
        <Suspense fallback={null}>
          <PartMesh
            url={part.url}
            tint={tint}
            orient={item.orient}
            faceMode={faceMode}
            onDims={(d) => onDims(item.uid, d)}
            onFace={(n) => onFace(item.uid, n)}
          />
        </Suspense>
      </group>
      {selected && !faceMode && obj ? (
        <TransformControls
          object={obj}
          mode={mode}
          size={0.8}
          showX={mode !== "rotate"}
          showY={mode !== "rotate"}
          showZ={mode !== "translate"}
          space={mode === "translate" ? "world" : "local"}
          translationSnap={null}
          rotationSnap={mode === "rotate" && !freeRotate ? Math.PI / 12 : null}
          scaleSnap={null}
          onMouseDown={() => {
            onOrbitLock(true);
            onBegin();
          }}
          onMouseUp={() => onOrbitLock(false)}
          onObjectChange={() => {
            const g = groupRef.current;
            if (!g) return;
            // Z locked to the bed; rotation about Z only; scale uniform.
            g.position.z = 0;
            g.rotation.x = 0;
            g.rotation.y = 0;
            const s = mode === "scale" ? g.scale.x : item.scale;
            g.scale.setScalar(s);
            onChange(item.uid, {
              x_mm: g.position.x,
              y_mm: g.position.y,
              rot_z_deg: THREE.MathUtils.radToDeg(g.rotation.z),
              scale: s,
            });
          }}
        />
      ) : null}
    </>
  );
});

function BedVolume({ bed }: { bed: Bed }) {
  const h = bed.height ?? 0;
  const edges = useMemo(() => {
    const box = new THREE.BoxGeometry(bed.x_mm, bed.y_mm, h || 1);
    const e = new THREE.EdgesGeometry(box);
    box.dispose();
    return e;
  }, [bed.x_mm, bed.y_mm, h]);
  useEffect(() => () => edges.dispose(), [edges]);
  return (
    <group>
      <mesh position={[bed.x_mm / 2, bed.y_mm / 2, -0.05]} onClick={(e) => e.stopPropagation()}>
        <planeGeometry args={[bed.x_mm, bed.y_mm]} />
        <meshStandardMaterial color="#1e293b" transparent opacity={0.85} side={THREE.DoubleSide} />
      </mesh>
      <gridHelper
        args={[Math.max(bed.x_mm, bed.y_mm), Math.round(Math.max(bed.x_mm, bed.y_mm) / 10), "#475569", "#334155"]}
        position={[bed.x_mm / 2, bed.y_mm / 2, 0]}
        rotation={[Math.PI / 2, 0, 0]}
      />
      {h > 0 ? (
        <mesh position={[bed.x_mm / 2, bed.y_mm / 2, h / 2]}>
          <boxGeometry args={[bed.x_mm, bed.y_mm, h]} />
          <meshBasicMaterial color="#2dd4bf" transparent opacity={0.05} depthWrite={false} />
        </mesh>
      ) : null}
      <lineSegments position={[bed.x_mm / 2, bed.y_mm / 2, (h || 1) / 2]}>
        <primitive object={edges} attach="geometry" />
        <lineBasicMaterial color="#2dd4bf" transparent opacity={0.6} />
      </lineSegments>
    </group>
  );
}

function OrbitTarget({ bed, locked }: { bed: Bed; locked: boolean }) {
  return <OrbitControls makeDefault enabled={!locked} target={[bed.x_mm / 2, bed.y_mm / 2, 0]} />;
}

export default function PlateScene({
  bed,
  items,
  parts,
  selected,
  fitsByUid,
  mode,
  freeRotate,
  orbitLocked,
  faceMode,
  onSelect,
  onDims,
  onFace,
  onBegin,
  onChange,
  onOrbitLock,
}: {
  bed: Bed;
  items: PlateItem[];
  parts: Map<string, ScenePart>;
  selected: string | null;
  fitsByUid: Map<string, boolean>;
  mode: PlateMode;
  freeRotate: boolean;
  orbitLocked: boolean;
  faceMode: boolean;
  onSelect: (uid: string | null) => void;
  onDims: (uid: string, dims: { w_mm: number; d_mm: number; h_mm: number }) => void;
  onFace: (uid: string, worldNormal: Vec3) => void;
  onBegin: () => void;
  onChange: (uid: string, fields: { x_mm: number; y_mm: number; rot_z_deg: number; scale: number }) => void;
  onOrbitLock: (locked: boolean) => void;
}) {
  const reach = Math.max(bed.x_mm, bed.y_mm);
  // Z-up comes from the camera's explicit `up` below; the global
  // Object3D.DEFAULT_UP is deliberately left alone (it leaks into every other
  // three.js scene in the app).
  const urls = useMemo(() => [...parts.values()].map((p) => p.url), [parts]);
  const urlsRef = useRef(urls);
  useEffect(() => {
    urlsRef.current = urls;
  });
  // Drop the cached GLTFs when the editor closes.
  useEffect(
    () => () => {
      for (const u of urlsRef.current) useGLTF.clear(u);
    },
    [],
  );
  return (
    <Canvas
      frameloop="demand"
      camera={{ position: [bed.x_mm / 2, -reach * 0.9, reach * 0.9], up: [0, 0, 1], fov: 40, near: 1, far: reach * 20 }}
      onPointerMissed={() => onSelect(null)}
    >
      <ambientLight intensity={1.1} />
      <directionalLight position={[reach, -reach, reach * 2]} intensity={2.2} />
      <directionalLight position={[-reach, reach, reach]} intensity={0.8} />
      <FaceCursor active={faceMode} />
      <BedVolume bed={bed} />
      <OrbitTarget bed={bed} locked={orbitLocked} />
      {items.map((item) => {
        const part = parts.get(partKey(item));
        return part ? (
          <PlatePart
            key={item.uid}
            item={item}
            part={part}
            selected={item.uid === selected}
            fits={fitsByUid.get(item.uid) ?? true}
            mode={mode}
            freeRotate={freeRotate}
            faceMode={faceMode}
            onSelect={onSelect}
            onDims={onDims}
            onFace={onFace}
            onBegin={onBegin}
            onChange={onChange}
            onOrbitLock={onOrbitLock}
          />
        ) : null;
      })}
    </Canvas>
  );
}
