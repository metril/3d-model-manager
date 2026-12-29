/**
 * The saved assembly inside ModelViewer's Bounds/Resize stack: one group turned
 * Z-up to Y-up (and centred on the ground), one `GltfPart` per copy. Lazy chunk
 * only.
 */
import { Suspense, useEffect, useMemo, useRef } from "react";
import type * as THREE from "three";
import { useThree } from "@react-three/fiber";
import { useGLTF } from "@react-three/drei";

import type { AssemblySceneModel } from "@/components/viewer/assembly/useAssemblyView";
import { GltfPart, PartErrorBoundary } from "@/components/viewer/GltfPart";
import { accentColor } from "@/components/viewer/guide/accent";
import { GuideDriver } from "@/components/viewer/guide/GuideDriver";
import { HardwareLayer } from "@/components/viewer/guide/HardwareLayer";
import type { Shading } from "@/components/viewer/tools";
import type { ViewerPart } from "@/components/viewer/viewable";

export function AssemblyScene({
  model,
  parts,
  shading,
  edges,
  plane,
  onLoaded,
  registerGroup,
}: {
  model: AssemblySceneModel;
  parts: ViewerPart[];
  shading: Shading;
  edges: boolean;
  plane: THREE.Plane | null;
  onLoaded: (id: number, box: THREE.Box3, triangles: number) => void;
  registerGroup: (id: number, group: THREE.Group | null) => void;
}) {
  const visible = new Map(parts.map((part) => [part.id, part.visible]));
  const invalidate = useThree((state) => state.invalidate);
  useEffect(() => invalidate(), [model.offsets, parts, invalidate]);

  const frame = useRef<THREE.Group>(null);
  const guide = model.guide;
  const gl = useThree((state) => state.gl);
  const playingGuide = guide !== undefined;
  const accent = useMemo(() => (playingGuide ? accentColor(gl.domElement, "#2563eb") : undefined), [playingGuide, gl]);

  // A failed load stays cached by the loader: forget it on leaving, so the next
  // visit tries again.
  const failed = useRef(new Set<string>());
  useEffect(() => {
    const urls = failed.current;
    return () => urls.forEach((url) => useGLTF.clear(url));
  }, []);

  return (
    <group position={model.shift}>
      <group ref={frame} rotation={[-Math.PI / 2, 0, 0]}>
        {model.instances.map((instance) => {
          const phase = guide?.motions.get(instance.id)?.phase;
          return (
            // The guide moves this wrapper, named for it to find.
            <group key={`${instance.id}:${instance.url}`} name={String(instance.id)}>
              <PartErrorBoundary
                onError={() => {
                  failed.current.add(instance.url);
                  model.onFail(instance.url);
                }}
              >
                <Suspense fallback={null}>
                  <GltfPart
                    id={instance.id}
                    url={instance.url}
                    color={model.colors.get(instance.componentId)}
                    visible={visible.get(instance.id) ?? false}
                    shading={shading}
                    edges={edges}
                    plane={plane}
                    offset={guide ? undefined : model.offsets.get(instance.id)}
                    onLoaded={onLoaded}
                    registerGroup={registerGroup}
                    instance={instance}
                    onMeasured={model.onMeasured}
                    highlight={model.selected.has(instance.componentId)}
                    glow={phase === "new" ? accent : undefined}
                    fitted={phase === "fitted"}
                  />
                </Suspense>
              </PartErrorBoundary>
            </group>
          );
        })}
        {guide && model.playback && (
          <HardwareLayer
            places={guide.hardware}
            selected={model.selected}
            playback={model.playback}
            shading={shading}
            plane={plane}
          />
        )}
      </group>
      {model.playback && <GuideDriver model={model} playback={model.playback} frame={frame} />}
    </group>
  );
}
