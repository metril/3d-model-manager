/**
 * One GLB on the stage, with owned materials. Imported only by the lazy
 * ModelViewer chunk (three.js must stay out of the main bundle).
 */
import { Component, useCallback, useEffect, useLayoutEffect, useMemo, type ReactNode } from "react";
import * as THREE from "three";
import { useThree } from "@react-three/fiber";
import { useGLTF } from "@react-three/drei";

import type { FileBox, Instance } from "@/components/viewer/assembly/assemblyMath";
import { acquireGlb, releaseGlb } from "@/components/viewer/glbRefs";
import { applyColorOverride } from "@/components/viewer/materialColor";
import type { Shading } from "@/components/viewer/tools";
import { ZERO_OFFSET } from "@/components/viewer/viewable";

const HIGHLIGHT = "#2563eb";
const FITTED = "#8b9099";

/** A part already in place: its own colour, held back. */
function softened(color: string | undefined): string {
  if (!color) return FITTED;
  return `#${new THREE.Color(color).lerp(new THREE.Color(FITTED), 0.45).getHexString()}`;
}

/** A marked part: its own colour, a little towards the mark. */
function marked(color: string | undefined): string {
  return `#${new THREE.Color(color ?? "#cccccc").lerp(new THREE.Color(HIGHLIGHT), 0.25).getHexString()}`;
}

const EDGE_ANGLE = 30;
const edgeCache = new WeakMap<THREE.BufferGeometry, THREE.EdgesGeometry>();
function edgesOf(geometry: THREE.BufferGeometry): THREE.EdgesGeometry {
  let found = edgeCache.get(geometry);
  if (!found) edgeCache.set(geometry, (found = new THREE.EdgesGeometry(geometry, EDGE_ANGLE)));
  return found;
}

/** One assembly copy: the part's node (its transform is part-to-file, Z-up mm),
 * or the whole-file GLB turned back from Y-up; then the placement. */
function placedObject(scene: THREE.Object3D, nodeName: string | null, placement: Instance["placement"]): THREE.Object3D {
  const placed = new THREE.Group();
  placed.position.set(...placement.position);
  placed.quaternion.set(...placement.rotation);
  if (nodeName) {
    const node = scene.getObjectByName(nodeName);
    if (!node) throw new Error(`no node ${nodeName}`);
    placed.add(node.clone(true));
  } else {
    const upright = new THREE.Group();
    upright.rotation.x = Math.PI / 2;
    upright.add(scene.clone(true));
    // The file's own box, before the placement: the document carries none.
    placed.userData.fileBox = new THREE.Box3().setFromObject(upright);
    placed.add(upright);
  }
  return placed;
}

function ownedMaterialsOf(mesh: THREE.Mesh): THREE.Material[] {
  return Array.isArray(mesh.material) ? mesh.material : [mesh.material];
}

function forEachMesh(object: THREE.Object3D, fn: (mesh: THREE.Mesh) => void) {
  object.traverse((child) => {
    const mesh = child as THREE.Mesh;
    if (mesh.isMesh && mesh.material) fn(mesh);
  });
}

// A tiny local class -- same rationale as `ViewerErrorBoundary` in
// `ViewerStage.tsx` (no hook form for error boundaries, no
// `react-error-boundary` dependency). Scoped to ONE part's subtree: a
// corrupt/unparseable GLB now only takes out its own `<group>`, not the
// combined scene every other checked part renders into, and not the whole
// `ModelViewer` (which `ViewerErrorBoundary` still guards for a crash that
// isn't part-scoped, e.g. a lighting/Canvas-level throw). Renders `null` on
// error rather than a placeholder card -- there's no per-part slot in the
// canvas layout to put one, and the part simply not appearing is enough of a
// signal alongside the still-working parts around it.
export class PartErrorBoundary extends Component<
  { children: ReactNode; onError?: () => void; fallback?: ReactNode },
  { hasError: boolean }
> {
  state = { hasError: false };

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  componentDidCatch() {
    this.props.onError?.();
  }

  render() {
    if (this.state.hasError) return this.props.fallback ?? null;
    return this.props.children;
  }
}

/**
 * One combinable GLB part. Unifies the old `GltfModel`/`RecoloredModel`
 * split -- every mount now OWNS its materials (clones each mesh's material
 * once, geometry and textures stay shared with drei's `useGLTF` cache) so a
 * `color` can always be applied/cleared imperatively without ever touching
 * the shared cache materials (which would bleed the color into every other
 * mount of the same content-addressed blob). The original material is
 * stashed on the clone's `userData.__source` so clearing a color can restore
 * it exactly instead of needing a second network round-trip or a re-clone.
 *
 * Also measures the part's own native-mm `Box3` and triangle count once, in
 * the same `useMemo` pass, while the clone is still unparented -- reported
 * upward via `onLoaded` so `ModelViewer` can union every loaded part's box
 * into the combined `Resize`/`Bounds` target without each part fighting over
 * its own separate `Center`/`Resize` (which would destroy their relative
 * positions -- see the header comment on the scene graph below).
 */
export function GltfPart({
  id,
  url,
  color,
  visible,
  shading,
  edges = false,
  plane,
  offset,
  onLoaded,
  registerGroup,
  instance,
  onMeasured,
  highlight = false,
  glow,
  fitted = false,
}: {
  id: number;
  url: string;
  color: string | undefined;
  visible: boolean;
  /** Task 5 "inspection tools" + R10 X-ray -- see the owned-materials effect
   * below for what each mode actually sets. */
  shading: Shading;
  /** Lines along the part's edges. */
  edges?: boolean;
  /** Task 5 cross-section: a world-space (normalized-scene) clipping plane,
   * or `null` when sectioning is off. Constructed by `ModelViewer` from
   * `tools.section` via `tools.ts`'s `sectionPlaneParams` -- this component
   * only assigns it onto its owned materials, it never computes plane math
   * itself. */
  plane: THREE.Plane | null;
  /** Task 5 explode view: this part's position offset (native mm, see
   * `ModelViewer`'s `offsets` memo for why native mm rather than normalized
   * scene units), applied to the part's own `<group>` so it moves along
   * with the rest of `Resize`'s scaling. `undefined` (not yet in
   * `loadedParts`, e.g. still loading) falls back to `ZERO_OFFSET`. */
  offset?: [number, number, number];
  onLoaded: (id: number, box: THREE.Box3, triangles: number) => void;
  /** Registers this part's outer `<group>` into `ModelViewer`'s per-part
   * group map (null on unmount) so `getVisibleBox` can measure the visible
   * parts' world-space union at fit time. Both `registerGroup` and `id` are
   * stable, so the memoized callback ref below keeps a stable identity --
   * React then only invokes it on actual mount/unmount, not on every
   * render. */
  registerGroup: (id: number, group: THREE.Group | null) => void;
  /** A saved assembly's copy of a part (stable identity); reports its
   * assembled box instead of the measured one. */
  instance?: Instance;
  onMeasured?: (url: string, box: FileBox) => void;
  highlight?: boolean;
  /** Guide playback: the accent of a part being fitted now. */
  glow?: string;
  /** Guide playback: already in place, so held back. */
  fitted?: boolean;
}) {
  const { scene } = useGLTF(url);
  // Refcounted: the last part using this url evicts + disposes the cached glTF.
  useEffect(() => {
    acquireGlb(url);
    return () => releaseGlb(url, scene);
  }, [url, scene]);

  const handleGroupRef = useCallback(
    (group: THREE.Group | null) => registerGroup(id, group),
    [registerGroup, id],
  );

  // Not `instance` itself: a new assembly frame must not re-clone the part.
  const node = instance?.node;
  const placement = instance?.placement;
  const { object, triangles } = useMemo(() => {
    const cloned = placement ? placedObject(scene, node ?? null, placement) : scene.clone(true);
    let triCount = 0;
    forEachMesh(cloned, (mesh) => {
      const clone = (material: THREE.Material) => {
        const owned = material.clone(); // never mutate the shared cache material
        owned.userData.__source = material;
        return owned;
      };
      mesh.material = Array.isArray(mesh.material) ? mesh.material.map(clone) : clone(mesh.material);

      const geometry = mesh.geometry;
      const index = geometry.index;
      triCount += index ? index.count / 3 : (geometry.attributes.position?.count ?? 0) / 3;
    });
    return { object: cloned, triangles: triCount };
  }, [scene, node, placement]);

  // A file view measures the clone while it is still unparented (native mm, no
  // Resize/Center/group scaling). A saved assembly reports its assembled Y-up
  // box instead, which a whole file has only once `onMeasured` has answered.
  const isInstance = instance !== undefined;
  const assembled = instance?.box;
  const box = useMemo(() => {
    if (!isInstance) return new THREE.Box3().setFromObject(object);
    return assembled
      ? new THREE.Box3(new THREE.Vector3(...assembled.min), new THREE.Vector3(...assembled.max))
      : null;
  }, [object, isInstance, assembled]);

  useLayoutEffect(() => {
    const file = object.userData.fileBox as THREE.Box3 | undefined;
    if (file && !file.isEmpty()) onMeasured?.(url, [file.min.toArray(), file.max.toArray()]);
  }, [object, url, onMeasured]);

  useLayoutEffect(() => {
    if (box) onLoaded(id, box, triangles);
  }, [id, box, triangles, onLoaded]);

  // Dispose the materials WE cloned above when this part is unmounted -- R3F
  // does not auto-dispose externally-created `<primitive>` objects, so
  // without this every mount would leak owned materials. Geometries and
  // textures are NOT disposed here: they're still owned by drei's `useGLTF`
  // cache and may be shared with other mounts of the same url.
  useEffect(() => {
    return () => {
      forEachMesh(object, (mesh) => {
        ownedMaterialsOf(mesh).forEach((material) => material.dispose());
      });
    };
  }, [object]);

  const invalidate = useThree((state) => state.invalidate);

  // A single imperative traversal over the owned materials for every Task 5
  // inspection toggle (recolor/shading/section), so none of them ever
  // re-clones the scene. Clearing `color` restores each material's `.color`
  // from the `__source` stashed above. `shading`/`clippingPlanes` apply
  // unconditionally to every owned material (not gated on `std.color` the
  // way recolor is) -- both are meaningful even on a material with no
  // `.color` property.
  //
  // R10 X-ray reuses the same `__source` clone `color` restore already
  // relies on: entering xray sets `transparent`/`opacity`/`depthWrite`/
  // `side` for a see-through double-sided look, and leaving it (back to
  // "solid" OR "wireframe" -- wireframe wants the material's normal opaque
  // properties too, just with edges drawn) restores all four straight from
  // the untouched source material rather than hand-tracking what they used
  // to be.
  const shown = highlight ? marked(color) : fitted ? softened(color) : color;
  useEffect(() => {
    forEachMesh(object, (mesh) => {
      ownedMaterialsOf(mesh).forEach((material) => {
        const std = material as THREE.MeshStandardMaterial;
        const source = material.userData.__source as THREE.MeshStandardMaterial | undefined;
        applyColorOverride(std, source, shown);
        std.wireframe = shading === "wireframe";
        if (shading === "xray") {
          material.transparent = true;
          material.opacity = 0.35;
          material.depthWrite = false;
          material.side = THREE.DoubleSide;
        } else if (source) {
          material.transparent = source.transparent;
          material.opacity = source.opacity;
          material.depthWrite = source.depthWrite;
          material.side = source.side;
        }
        material.clippingPlanes = plane ? [plane] : null;
        if (std.emissive) {
          if (highlight) std.emissive.set(HIGHLIGHT);
          else if (source?.emissive) std.emissive.copy(source.emissive);
          std.emissiveIntensity = highlight ? 0.15 : (source?.emissiveIntensity ?? 1);
        }
      });
    });
    invalidate();
  }, [object, shown, shading, plane, highlight, invalidate]);

  // Dark lines, or light ones on a dark part.
  useEffect(() => {
    // Marked parts and those being fitted are outlined, never painted over: the
    // screws in them stay in sight.
    const outline = highlight ? HIGHLIGHT : glow;
    if ((!edges && !outline) || shading === "wireframe") return;
    const base = new THREE.Color(shown ?? "#cccccc");
    const { l } = base.getHSL({ h: 0, s: 0, l: 0 });
    const material = new THREE.LineBasicMaterial({
      color: outline ?? (l < 0.3 ? "#aab2bd" : "#14171b"),
      transparent: true,
      opacity: outline ? 1 : l < 0.3 ? 0.55 : 0.6,
      clippingPlanes: plane ? [plane] : null,
    });
    const added: THREE.LineSegments[] = [];
    const draw = () => {
      const meshes: THREE.Mesh[] = [];
      forEachMesh(object, (mesh) => void meshes.push(mesh));
      for (const mesh of meshes) {
        const lines = new THREE.LineSegments(edgesOf(mesh.geometry), material);
        lines.raycast = () => {};
        mesh.add(lines);
        added.push(lines);
      }
      invalidate();
    };
    let ready = true;
    forEachMesh(object, (mesh) => void (ready &&= edgeCache.has(mesh.geometry)));
    let timer = 0;
    if (ready) draw();
    // One part at a time, once the parts themselves are up.
    else timer = window.setTimeout(draw, 600 + (id % 40) * 60);
    return () => {
      window.clearTimeout(timer);
      added.forEach((lines) => lines.removeFromParent());
      material.dispose();
      invalidate();
    };
  }, [id, object, edges, shading, shown, highlight, glow, plane, invalidate]);

  return (
    <group ref={handleGroupRef} visible={visible} position={offset ?? ZERO_OFFSET}>
      <primitive object={object} />
    </group>
  );
}
