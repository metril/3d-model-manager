/**
 * The saved assembly inside ModelViewer's Bounds/Resize stack: one group turned
 * Z-up to Y-up (and centred on the ground), one `GltfPart` per copy. Lazy chunk
 * only.
 */
import { Suspense, useEffect, useRef } from "react";
import type * as THREE from "three";
import { useThree } from "@react-three/fiber";
import { useGLTF } from "@react-three/drei";

import type { AssemblySceneModel } from "@/components/viewer/assembly/useAssemblyView";
import { GltfPart, PartErrorBoundary } from "@/components/viewer/GltfPart";
import type { Shading } from "@/components/viewer/tools";
import type { ViewerPart } from "@/components/viewer/viewable";

export function AssemblyScene({
  model,
  parts,
  shading,
  plane,
  onLoaded,
  registerGroup,
}: {
  model: AssemblySceneModel;
  parts: ViewerPart[];
  shading: Shading;
  plane: THREE.Plane | null;
  onLoaded: (id: number, box: THREE.Box3, triangles: number) => void;
  registerGroup: (id: number, group: THREE.Group | null) => void;
}) {
  const visible = new Map(parts.map((part) => [part.id, part.visible]));
  const invalidate = useThree((state) => state.invalidate);
  useEffect(() => invalidate(), [model.offsets, parts, invalidate]);

  // A failed load stays cached by the loader: forget it on leaving, so the next
  // visit tries again.
  const failed = useRef(new Set<string>());
  useEffect(() => {
    const urls = failed.current;
    return () => urls.forEach((url) => useGLTF.clear(url));
  }, []);

  return (
    <group position={model.shift}>
      <group rotation={[-Math.PI / 2, 0, 0]}>
        {model.instances.map((instance) => (
          <PartErrorBoundary
            key={`${instance.id}:${instance.url}`}
            onError={() => {
              failed.current.add(instance.url);
              model.onFail(instance.url);
            }}
          >
            <Suspense fallback={null}>
              <GltfPart
                id={instance.id}
                url={instance.url}
                color={undefined}
                visible={visible.get(instance.id) ?? false}
                shading={shading}
                plane={plane}
                offset={model.offsets.get(instance.id)}
                onLoaded={onLoaded}
                registerGroup={registerGroup}
                instance={instance}
                onMeasured={model.onMeasured}
                highlight={model.selected.has(instance.componentId)}
              />
            </Suspense>
          </PartErrorBoundary>
        ))}
      </group>
    </group>
  );
}
