import { useMemo } from "react";
import { useParams, useSearch } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";

import { useAssembly, useColorPick, type Assembly } from "@/api/assemblies";
import { useAuth } from "@/api/auth";
import { useGuideOutline } from "@/api/guides";
import { canEditModel } from "@/components/model-detail/permissions";
import { useModel } from "@/api/library";
import { useAssemblyView, type AssemblyInitial } from "@/components/viewer/assembly/useAssemblyView";
import type { BackgroundPreset } from "@/components/viewer/background";
import type { LightingPreset } from "@/components/viewer/lighting";
import { decodePartColors } from "@/components/viewer/partColors";
import { ViewerStage } from "@/components/viewer/ViewerStage";
import { useViewerScene } from "@/components/viewer/useViewerScene";
import { glbFiles } from "@/components/viewer/viewable";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { parsePlate, type WindowSearch } from "@/pages/viewerWindowSearch";
import type { FileOut } from "@/api/types";
import type { SectionAxis, SectionState, ViewerToolsState } from "@/components/viewer/tools";


function Centered({ children }: { children: React.ReactNode }) {
  return (
    <div className="grid h-svh w-svw place-items-center bg-background text-sm text-muted-foreground">
      {children}
    </div>
  );
}

function parseIds(ids: string | undefined): Set<number> {
  return new Set(
    (ids ?? "")
      .split(",")
      .filter((segment) => segment !== "") // Number("") is 0, not NaN -- drop empties first
      .map(Number)
      .filter((id) => Number.isInteger(id)),
  );
}

/** Decode `?bg=`/`?bgc=` into a background seed. Newer links carry the preset
 * name (`studio`, `custom`, …) so the window's Background control lands on the
 * right segment; `bgc` carries the custom hex. Older links (pre-preset) put a
 * resolved `#rrggbb` straight in `bg` -- treat that as a custom color so those
 * bookmarks still render exactly what they used to. An unknown preset string
 * degrades to the studio default inside `useViewerBackground`. */
function decodeBackground(
  bg: string | undefined,
  bgc: string | undefined,
): { preset: BackgroundPreset; custom?: string } {
  if (!bg) return { preset: "studio" };
  if (bg.startsWith("#")) return { preset: "custom", custom: bg };
  return { preset: bg as BackgroundPreset, custom: bgc };
}

const SECTION_AXES: readonly SectionAxis[] = ["x", "y", "z"];

function clamp01(value: number): number {
  return Math.min(1, Math.max(0, value));
}

/** Decode `?sec=<axis>:<t>` (e.g. `"x:0.35"`, see `openInWindow`) into a
 * `SectionState`. Anything that doesn't parse cleanly -- missing colon,
 * unknown axis, non-numeric `t` -- drops the WHOLE section rather than
 * guessing a default: a malformed link should render as "section off", not
 * silently enable one with a made-up axis/position. */
function decodeSection(sec: string | undefined): SectionState | undefined {
  if (!sec) return undefined;
  const [axis, tRaw] = sec.split(":");
  if (axis === undefined || tRaw === undefined) return undefined;
  if (!(SECTION_AXES as readonly string[]).includes(axis)) return undefined;
  const t = Number(tRaw);
  if (!Number.isFinite(t)) return undefined;
  return { enabled: true, axis: axis as SectionAxis, t: clamp01(t) };
}

/** Decode the Task 6 view-tools params into `useViewerScene`'s
 * `initial.tools` -- only the keys actually present in the URL are set, so
 * everything else falls through to `DEFAULT_TOOLS` inside `useViewerTools`.
 * `grid` is the one field `openInWindow` always writes (see its comment);
 * decoding it unconditionally when present just mirrors that -- a link
 * missing `grid` entirely (hand-typed, or from before Task 6) still falls
 * back to the hook's own default/localStorage-read behavior by leaving the
 * key absent here. */
function decodeTools(search: WindowSearch): Partial<ViewerToolsState> {
  const tools: Partial<ViewerToolsState> = {};
  if (search.grid !== undefined) tools.grid = search.grid !== "0";
  if (search.edges !== undefined) tools.edges = search.edges !== "0";
  if (search.agrid !== undefined) tools.assemblyGrid = search.agrid !== "0";
  if (search.aedges !== undefined) tools.assemblyEdges = search.aedges !== "0";
  if (search.wf === "1") tools.shading = "wireframe";
  else if (search.xr === "1") tools.shading = "xray";
  if (search.rot === "1") tools.autoRotate = true;
  if (search.cam === "o") tools.ortho = true;

  const section = decodeSection(search.sec);
  if (section) tools.section = section;

  if (search.ex !== undefined) {
    const explode = Number(search.ex);
    if (Number.isFinite(explode)) tools.explode = clamp01(explode);
  }

  return tools;
}

function decodeAssembly(search: WindowSearch): AssemblyInitial {
  const explode = Number(search.ex);
  const step = Number(search.st);
  return {
    viewId: search.av,
    explode: Number.isFinite(explode) ? clamp01(explode) : 0,
    step: Number.isInteger(step) && step > 0 ? step : null,
  };
}

/** The loaded half: the model's GLB parts are known, so it can call
 * `useViewerScene` unconditionally (hook rules forbid it after the early
 * returns above). Seeds the scene from the URL and renders the SAME stage as
 * the inline tab and Expand dialog -- full parts checklist, per-part colors,
 * Background, and Lighting -- so the pop-out is no longer a bare canvas. */
function ViewerWindow({
  slug,
  files,
  search,
  saved,
  revisionFiles,
  revisionId,
  ownerId,
}: {
  slug: string;
  files: FileOut[];
  search: WindowSearch;
  saved: Assembly | null;
  revisionFiles: FileOut[];
  revisionId: number | undefined;
  ownerId: number | null | undefined;
}) {
  // As in the other views: the guide's printed colours, and who may pick.
  const outline = useGuideOutline(saved ? revisionId : undefined).data;
  const auth = useAuth();
  const pick = useColorPick(revisionId, canEditModel(auth, { created_by_user_id: ownerId ?? null }));
  const assembly = useAssemblyView(saved, revisionFiles, decodeAssembly(search), "", outline?.parts, pick);
  const requestedIds = parseIds(search.ids);
  const validRequested = files.filter((file) => requestedIds.has(file.id)).map((file) => file.id);
  // No ids -> show every part (the old "open the whole model" behavior). Ids
  // that no longer match any part (a stale link) fall back to the first part
  // rather than a blank window; the checklist lets the user pick from there.
  const checkedIds =
    requestedIds.size === 0
      ? files.map((file) => file.id)
      : validRequested.length > 0
        ? validRequested
        : files.slice(0, 1).map((file) => file.id);

  const { stageProps } = useViewerScene({
    slug,
    files,
    // The window is a pure URL-derived view: it reads its parts, colors,
    // background, and lighting from the URL and writes none of them back, so
    // popping out and comparing settings never mutates the tab's saved prefs.
    persist: false,
    initial: {
      checkedIds,
      colors: decodePartColors(search.colors),
      background: decodeBackground(search.bg, search.bgc),
      lighting: (search.light ?? "studio") as LightingPreset,
      tools: decodeTools(search),
      blob: search.blob,
      plate: parsePlate(search.plate, search.blob, files),
    },
  });

  return (
    <div className="flex h-svh w-svw flex-col gap-2 bg-background p-2">
      <ViewerStage {...stageProps} assembly={assembly} variant="window" showWindowButtons={false} />
    </div>
  );
}

/** Standalone, chrome-less 3D viewer (M8 G1) rendered in its own browser
 * window via `window.open('/viewer/$slug?ids=&bg=&bgc=&light=&colors=')`.
 * Self-contained: it re-fetches the model and derives its parts + appearance
 * from the URL, so multiple windows (or one part per window) are independent.
 * Lives OUTSIDE the AppShell (no nav rail) but inside the session guard. */
export function ViewerWindowPage() {
  const { slug } = useParams({ strict: false });
  const search = useSearch({ strict: false }) as WindowSearch;
  const modelQuery = useModel(slug ?? "");
  const { t } = useTranslation();
  const model = modelQuery.data;
  const assemblyQuery = useAssembly(search.asm === "1" ? model?.current_revision?.id : undefined);
  const saved = assemblyQuery.data ?? null;
  const glbable = useMemo(() => (model ? glbFiles(model) : []), [model]);

  if (modelQuery.isLoading || assemblyQuery.isLoading) {
    return (
      <div className="h-svh w-svw bg-background p-2">
        <Skeleton className="h-full w-full rounded-lg" />
      </div>
    );
  }

  if (modelQuery.isError && !model) {
    return (
      <Centered>
        <div className="flex flex-col items-center gap-3">
          <p>{t("viewer.loadError")}</p>
          <Button type="button" variant="outline" size="sm" onClick={() => void modelQuery.refetch()}>
            {t("viewer.retry")}
          </Button>
        </div>
      </Centered>
    );
  }
  if (!model) return <Centered>{t("viewer.modelNotFound")}</Centered>;
  if (glbable.length === 0 && !saved) return <Centered>{t("viewer.noRenderable")}</Centered>;

  return (
    <ViewerWindow
      slug={model.slug}
      files={glbable}
      search={search}
      saved={saved}
      revisionFiles={model.current_revision?.files ?? []}
      revisionId={model.current_revision?.id}
      ownerId={model.created_by_user_id}
    />
  );
}
