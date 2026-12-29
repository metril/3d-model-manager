/**
 * Viewer tools state (build-plate grid, wireframe, auto-rotate, ortho
 * camera, cross-section, explode) + persistence. Mirrors `lighting.ts`'s
 * persisted-hook shape, but only ONE field (`grid`) is actually persisted --
 * the rest are session-only view toggles that shouldn't outlive the tab (an
 * exploded/wireframed/auto-rotating view left on from a previous session
 * would be a confusing default the next time a model opens, unlike the
 * grid, which is a stable preference). Leaf module, no three.js imports, so
 * it's safe to import from the main bundle (`useViewerScene.ts` holds the
 * state) as well as the lazy `ModelViewer` chunk (Global Constraints
 * "BUNDLE RULE") for the `ViewerToolsState`/`SceneStats` types.
 */
import { useCallback, useState } from "react";

export type SectionAxis = "x" | "y" | "z";

/** Task 5 inspection shading, mutually exclusive by construction (an enum,
 * not independent booleans): `"wireframe"` renders every owned material's
 * edges only (the pre-R10 `wireframe: boolean`), `"xray"` (R10) makes them
 * translucent double-sided instead (`transparent`/`opacity: 0.35`/
 * `depthWrite: false`/`side: DoubleSide` -- see `ModelViewer.tsx`'s
 * `GltfPart` owned-materials effect for where these apply and restore). */
export type Shading = "solid" | "wireframe" | "xray";

/** R10 camera presets: tweens the camera to look down a fixed world-space
 * direction (`ModelViewer.tsx`'s `CameraPresetTween`, reusing drei
 * `GizmoHelper`'s `tweenCamera` -- the same machinery the view-cube's face
 * clicks use) and refits to the current bounds. `null` means "no preset is
 * active" -- the default (an untouched load happens to frame roughly like
 * `"iso"`, but nobody chose that, so the segmented control shows nothing
 * selected rather than lying about it), and it goes back to `null` the
 * moment the user manually orbits (see `ModelViewer.tsx`'s
 * `OrbitPresetGuard`). */
export type CameraPreset = "iso" | "top" | "front" | "side" | null;

/** Cross-section clip state (Task 5 wires the actual clipping plane). `t` is
 * the sweep position along `axis`, 0..1 across the model's bounding box. */
export interface SectionState {
  enabled: boolean;
  axis: SectionAxis;
  t: number;
}

/** The combined visible scene's real-world size + triangle count, in mm --
 * reported by `ModelViewer` (see its stats-reporting effect) and rendered by
 * `ViewerStage`'s stats overlay chip via `formatStats`. */
export interface SceneStats {
  x: number;
  y: number;
  z: number;
  triangles: number;
}

/** A world-space (normalized-scene) clipping plane, as plain numbers --
 * `ModelViewer` constructs the actual `THREE.Plane` from this (see this
 * file's header: no three.js import here). */
export interface SectionPlaneParams {
  normal: [number, number, number];
  constant: number;
}

/** World-space clipping plane for the normalized scene. The model is
 * `Resize`-scaled by `s = 1 / maxDim` and `Center`-ed (x/z centered, bottom
 * at y=0) -- `size` is the pre-scale native-mm box size (`ModelViewer`'s
 * `allBox`) and `scaleFactor` is that same `s`. `normal` is the negative
 * unit axis (e.g. x -> `[-1, 0, 0]`): three.js clipping keeps a point `p`
 * where `dot(normal, p) + constant >= 0`, which for a negative normal
 * reduces to `p_axis <= constant`. World extents per axis: x/z are centered
 * around the origin (`[-size.a * s / 2, +size.a * s / 2]`); y runs from the
 * ground up (`[0, size.y * s]`) since `Center top` grounds the model at
 * y=0. `constant` sweeps from `worldMin` to `worldMax` as `t` goes 0 -> 1,
 * so `t=0` keeps only `p_axis <= worldMin` (nothing) and `t=1` keeps
 * `p_axis <= worldMax` (everything). */
export function sectionPlaneParams(
  section: SectionState,
  size: { x: number; y: number; z: number },
  scaleFactor: number,
): SectionPlaneParams {
  const { axis, t } = section;
  const normal: [number, number, number] =
    axis === "x" ? [-1, 0, 0] : axis === "y" ? [0, -1, 0] : [0, 0, -1];

  const extent = size[axis] * scaleFactor;
  const worldMin = axis === "y" ? 0 : -extent / 2;
  const worldMax = axis === "y" ? extent : extent / 2;
  const constant = worldMin + (worldMax - worldMin) * t;

  return { normal, constant };
}

export interface ViewerToolsState {
  grid: boolean; // build-plate grid (persisted)
  shading: Shading; // Task 5 wireframe + R10 xray
  edges: boolean; // dark lines along the parts' edges (persisted)
  // Assemblies and guides have their own two (persisted): see `assemblyTools`.
  assemblyGrid: boolean;
  assemblyEdges: boolean;
  autoRotate: boolean; // Task 4 wires
  ortho: boolean; // Task 4 wires
  section: SectionState; // Task 5 wires
  explode: number; // 0..1, Task 5 wires
  cameraPreset: CameraPreset; // R10 camera presets
}

/** The imperative surface `ModelViewer` publishes into `ViewerStage`'s
 * `viewerApiRef` (via `scene/helpers.tsx`'s `CaptureBridge`) for actions that
 * have no prop path from a DOM button click into a `<Canvas>` child --
 * today just the screenshot button. No three.js imports here (leaf module,
 * see the file header) -- the `Blob` this resolves is a canvas capture, not
 * a three.js type. */
export interface ViewerApi {
  screenshot: () => Promise<Blob | null>;
}

export const DEFAULT_TOOLS: ViewerToolsState = {
  grid: true,
  assemblyGrid: false,
  shading: "solid",
  edges: false,
  assemblyEdges: true,
  autoRotate: false,
  ortho: false,
  section: { enabled: false, axis: "x", t: 0.5 },
  explode: 0,
  cameraPreset: null,
};

/** `tools` as an assembly or guide sees them. */
export function assemblyTools(tools: ViewerToolsState): ViewerToolsState {
  return { ...tools, grid: tools.assemblyGrid, edges: tools.assemblyEdges };
}

/** A change made there, back in the shared state. */
export function assemblyPatch({ grid, edges, ...rest }: Partial<ViewerToolsState>): Partial<ViewerToolsState> {
  return {
    ...rest,
    ...(grid === undefined ? {} : { assemblyGrid: grid }),
    ...(edges === undefined ? {} : { assemblyEdges: edges }),
  };
}

const STORAGE_KEY = "viewer-tools";

const PLAIN_KEYS = ["grid", "edges"] as const;
const ASSEMBLY_KEYS = ["assemblyGrid", "assemblyEdges"] as const;
type StoredKey = (typeof PLAIN_KEYS)[number] | (typeof ASSEMBLY_KEYS)[number];
type StoredTools = Partial<Record<StoredKey, boolean>>;

function readStored(): StoredTools {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "{}") as StoredTools | null;
    return Object.fromEntries(
      [...PLAIN_KEYS, ...ASSEMBLY_KEYS].flatMap((key) => (typeof parsed?.[key] === "boolean" ? [[key, parsed[key]]] : [])),
    );
  } catch {
    // Corrupt JSON / disabled storage -- fall back to the defaults rather
    // than crashing the viewer tab over a persistence nicety.
    return {};
  }
}

function writeStored(patch: StoredTools): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...readStored(), ...patch }));
  } catch {
    // Best-effort only (private browsing / quota exceeded).
  }
}

/** Humanizes a triangle count for the stats chip: `842`, `12.4k`, `1.2M`. */
function formatTriangles(count: number): string {
  if (count >= 1_000_000) return `${(count / 1_000_000).toFixed(1)}M`;
  if (count >= 1_000) return `${(count / 1_000).toFixed(1)}k`;
  return `${Math.round(count)}`;
}

/** `"220.4 × 180.0 × 45.2 mm · 1.2M tris"` -- dims to 1 decimal (native GLB
 * units are mm, see `ModelViewer.tsx`'s stats-reporting effect), triangle
 * count humanized. */
export function formatStats(stats: SceneStats): string {
  const dims = [stats.x, stats.y, stats.z].map((value) => value.toFixed(1)).join(" × ");
  return `${dims} mm · ${formatTriangles(stats.triangles)} tris`;
}

/** Persists ONLY the grid and edges switches -- every other field is
 * session-only (see the file header). `initial` wins over the stored values,
 * which win over the defaults. `persist=false` (the pop-out window, the guide)
 * never writes the plain view's two back; `persistAssembly` lets a guide still
 * remember the assembly's. Only what the user changes is written. */
export function useViewerTools(
  initial?: Partial<ViewerToolsState>,
  persist = true,
  persistAssembly = persist,
): {
  tools: ViewerToolsState;
  setTools: (patch: Partial<ViewerToolsState>) => void;
} {
  const [tools, setToolsState] = useState<ViewerToolsState>(() => ({ ...DEFAULT_TOOLS, ...readStored(), ...initial }));

  const setTools = useCallback(
    (patch: Partial<ViewerToolsState>) => {
      const kept: StoredTools = {};
      for (const key of [...(persist ? PLAIN_KEYS : []), ...(persistAssembly ? ASSEMBLY_KEYS : [])]) {
        if (patch[key] !== undefined) kept[key] = patch[key];
      }
      if (Object.keys(kept).length > 0) writeStored(kept);
      setToolsState((prev) => ({ ...prev, ...patch }));
    },
    [persist, persistAssembly],
  );

  return { tools, setTools };
}
