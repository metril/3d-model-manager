/**
 * One GLB on the stage, with owned materials. Imported only by the lazy
 * ModelViewer chunk (three.js must stay out of the main bundle).
 */
import { Component, useCallback, useEffect, useLayoutEffect, useMemo, type ReactNode } from "react";
import * as THREE from "three";
import { useThree } from "@react-three/fiber";
import { useGLTF } from "@react-three/drei";

import type { Instance } from "@/components/viewer/assembly/assemblyMath";
import { acquireGlb, releaseGlb } from "@/components/viewer/glbRefs";
import { applyColorOverride } from "@/components/viewer/materialColor";
import type { Shading } from "@/components/viewer/tools";
import { ZERO_OFFSET } from "@/components/viewer/viewable";

const HIGHLIGHT = "#2563eb";

/** One assembly copy: the part's node (its transform is part-to-file, Z-up mm),
 * or the whole-file GLB turned back from Y-up; then the placement. */
function placedObject(scene: THREE.Object3D, instance: Instance): THREE.Object3D {
  const placed = new THREE.Group();
  placed.position.set(...instance.placement.position);
  placed.quaternion.set(...instance.placement.rotation);
  if (instance.node) {
    const node = scene.getObjectByName(instance.node);
    if (!node) throw new Error(`no node ${instance.node}`);
    placed.add(node.clone(true));
  } else {
    const upright = new THREE.Group();
    upright.rotation.x = Math.PI / 2;
    upright.add(scene.clone(true));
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
export class PartErrorBoundary extends Component<{ children: ReactNode; onError?: () => void }, { hasError: boolean }> {
  state = { hasError: false };

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  componentDidCatch() {
    this.props.onError?.();
  }

  render() {
    if (this.state.hasError) return null;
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
  plane,
  offset,
  onLoaded,
  registerGroup,
  instance,
  highlight = false,
}: {
  id: number;
  url: string;
  color: string | undefined;
  visible: boolean;
  /** Task 5 "inspection tools" + R10 X-ray -- see the owned-materials effect
   * below for what each mode actually sets. */
  shading: Shading;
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
  highlight?: boolean;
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

  const { object, box, triangles } = useMemo(() => {
    const cloned = instance ? placedObject(scene, instance) : scene.clone(true);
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
    // Measured while `cloned` is still unparented, so this is the part's
    // native mm bounding box -- no Resize/Center/group scaling applied yet.
    const nativeBox = instance?.box
      ? new THREE.Box3(new THREE.Vector3(...instance.box.min), new THREE.Vector3(...instance.box.max))
      : new THREE.Box3().setFromObject(cloned);
    return { object: cloned, box: nativeBox, triangles: triCount };
  }, [scene, instance]);

  useLayoutEffect(() => {
    onLoaded(id, box, triangles);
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
  useEffect(() => {
    forEachMesh(object, (mesh) => {
      ownedMaterialsOf(mesh).forEach((material) => {
        const std = material as THREE.MeshStandardMaterial;
        const source = material.userData.__source as THREE.MeshStandardMaterial | undefined;
        applyColorOverride(std, source, color);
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
          std.emissiveIntensity = highlight ? 0.6 : (source?.emissiveIntensity ?? 1);
        }
      });
    });
    invalidate();
  }, [object, color, shading, plane, highlight, invalidate]);

  return (
    <group ref={handleGroupRef} visible={visible} position={offset ?? ZERO_OFFSET}>
      <primitive object={object} />
    </group>
  );
}
