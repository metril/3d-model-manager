/** The 3D view with the play bar; here a highlighted part can be dragged. */
import { useEffect, useLayoutEffect, useMemo, useRef } from "react";
import { RotateCcwIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useViewerState } from "@/components/model-detail/dock/viewerState";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { MeshCanvas } from "@/components/viewer/ViewerStage";
import { PlaybackBar } from "@/components/viewer/guide/PlaybackBar";
import { assemblyTools } from "@/components/viewer/tools";
import { useViewerScene } from "@/components/viewer/useViewerScene";
import { useMediaQuery } from "@/lib/useMediaQuery";
import { glbFiles } from "@/components/viewer/viewable";
import { useEditor } from "./context";
import { updateAction } from "./draft";
import { updatePlace } from "./places";
import { PlacingControls, PlacingStatus } from "./Placing";
import { drawnHardware, slidePath } from "@/components/viewer/guide/hardware";
import { moveStart, samePath, startAxis } from "./paths";
import type { GuideDrag } from "@/components/viewer/guide/playback";
import type { GuideStep, GuideVector } from "@/api/types";

/** Drags the moves of the playing action that share the grabbed part's path. */
function useDrag(step: GuideStep | undefined, onDrag: (actionId: string) => void) {
  const { edit, draft } = useEditor();
  const { playback } = useViewerState();
  const items = useRef(draft.items);
  useLayoutEffect(() => {
    items.current = draft.items;
  });
  const latest = useRef(step);
  useLayoutEffect(() => {
    latest.current = step;
  });
  const count = useRef(0);
  useEffect(() => {
    playback.setDragger((componentId): GuideDrag | null => {
      const step = latest.current;
      const { actionId } = playback.getSnapshot();
      const action = step?.actions.find((a) => a.id === actionId);
      if (!step || !action) return null;
      const move = action.moves.find((m) => m.component === componentId);
      const added = action.adds.find((a) => a.component === componentId);
      const place = action.places?.find((p) => p.id === componentId);
      if (place) {
        const item = items.current.find((i) => i.id === place.item);
        const hardware = item && drawnHardware(item);
        if (!hardware) return null;
        const path = place.path ?? slidePath(place.axis, hardware);
        const key = `drag:${action.id}:${++count.current}`;
        return {
          axis: startAxis(path),
          to(delta) {
            const next = moveStart(path, delta);
            edit((d) => updateAction(d, step, action.id, (a) => updatePlace(a, place.id, { path: next })), key);
          },
          end: () => onDrag(action.id),
        };
      }
      if (!move && !added) return null;
      // One only added gets a path of its own, starting above.
      const path: GuideVector[] = move?.path ?? [[0, 0, 0], [0, 0, 0]];
      const moves = move ? action.moves : [...action.moves, { ...added!, path }];
      const key = `drag:${action.id}:${++count.current}`;
      return {
        axis: startAxis(path),
        to(delta) {
          const next = moveStart(path, delta);
          edit(
            (d) =>
              updateAction(d, step, action.id, (a) => ({
                ...a,
                moves: moves.map((m) => (m.component === componentId || (move && samePath(m.path, path)) ? { ...m, path: next } : m)),
              })),
            key,
          );
        },
        end: () => onDrag(action.id),
      };
    });
    return () => playback.setDragger(null);
  }, [playback, edit, onDrag]);
}

export function EditorStage({ step, onDrag }: { step: GuideStep | undefined; onDrag: (actionId: string) => void }) {
  const { t } = useTranslation();
  const { model, view, placing } = useEditor();
  const { assembly, assemblyLoading, playback, actions } = useViewerState();
  const glbable = useMemo(() => glbFiles(model), [model]);
  const { stageProps: stage } = useViewerScene({
    slug: model.slug,
    files: glbable,
    persist: false,
    rememberAssembly: true,
    defaultAllChecked: true,
    profilesHidden: true,
  });
  useDrag(step, onDrag);
  // As on the guide page: on a phone the cube would cover the model.
  const wide = useMediaQuery("(min-width: 640px)", true);
  const movable = view.steps.some((s) => Object.keys(s.components).length > 0);

  if (!assembly) {
    return assemblyLoading ? (
      <Skeleton className="h-full w-full" />
    ) : (
      <p className="flex h-full items-center justify-center p-4 text-center text-muted-foreground">
        {t("guideEditor.noAssembly")}
      </p>
    );
  }
  return (
    // Controls above and below the view, never over the model.
    <div className="flex h-full min-h-0 flex-col" data-testid="editor-stage">
      <div className="flex h-11 shrink-0 items-center gap-2 px-2">
        {placing && step ? (
          <PlacingStatus step={step} />
        ) : (
          <p className="min-w-0 flex-1 truncate text-xs text-muted-foreground">
            {movable ? t("guideEditor.dragHint") : t("guideEditor.orbitHint")}
          </p>
        )}
        <Button
          type="button"
          variant="outline"
          className="w-[110px]"
          onClick={() => {
            playback.setCameraOwned(false);
            stage.onFit();
          }}
        >
          <RotateCcwIcon />
          {t("guideEditor.resetView")}
        </Button>
      </div>
      <div className="relative min-h-0 flex-1 overflow-hidden">
        <MeshCanvas
          parts={assembly.parts}
          assembly={assembly.scene}
          background={stage.background}
          lighting={stage.lighting}
          tools={{ ...assemblyTools(stage.tools), grid: false }}
          plateSize={stage.plateSize}
          fitSignal={stage.fitSignal}
          apiRef={stage.viewerApiRef}
          onStats={stage.onStats}
          onPartLoaded={noop}
          onExplodeModeChange={noop}
          onCameraPresetClear={noop}
          viewCube={wide}
          hasCoverThumbnail={false}
        />
      </div>
      {/* Its height is kept while nothing plays, so the view never resizes. */}
      <div className="h-[3.25rem] shrink-0 px-2 py-1">
        {placing && step ? <PlacingControls step={step} /> : <PlaybackBar editor playback={playback} actions={actions} />}
      </div>
    </div>
  );
}

const noop = () => {};
