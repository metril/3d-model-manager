/** The 3D view with the play bar; here a highlighted part can be dragged. */
import { useEffect, useLayoutEffect, useMemo, useRef } from "react";
import { RotateCcwIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useViewerState } from "@/components/model-detail/dock/viewerState";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { MeshCanvas } from "@/components/viewer/ViewerStage";
import { PlaybackBar } from "@/components/viewer/guide/PlaybackBar";
import { useViewerScene } from "@/components/viewer/useViewerScene";
import { glbFiles } from "@/components/viewer/viewable";
import { useEditor } from "./context";
import { stepsOf, updateAction, type Draft } from "./draft";
import { moveStart, samePath, startAxis } from "./paths";
import type { GuideDrag } from "@/components/viewer/guide/playback";
import type { GuideVector } from "@/api/types";

const actionOf = (draft: Draft, id: string | null) =>
  stepsOf(draft)
    .flatMap((s) => s.actions)
    .find((a) => a.id === id);

/** Drags the moves of the playing action that share the grabbed part's path. */
function useDrag(onDrag: (actionId: string) => void) {
  const { draft, edit } = useEditor();
  const { playback } = useViewerState();
  const latest = useRef(draft);
  useLayoutEffect(() => {
    latest.current = draft;
  });
  const count = useRef(0);
  useEffect(() => {
    playback.setDragger((componentId): GuideDrag | null => {
      const action = actionOf(latest.current, playback.getSnapshot().actionId);
      if (!action) return null;
      const move = action.moves.find((m) => m.component === componentId);
      const added = action.adds.find((a) => a.component === componentId);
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
              updateAction(d, action.id, (a) => ({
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

export function EditorStage({ onDrag }: { onDrag: (actionId: string) => void }) {
  const { t } = useTranslation();
  const { model, draft } = useEditor();
  const { assembly, assemblyLoading, playback, actions } = useViewerState();
  const glbable = useMemo(() => glbFiles(model), [model]);
  const { stageProps: stage } = useViewerScene({
    slug: model.slug,
    files: glbable,
    persist: false,
    defaultAllChecked: true,
    profilesHidden: true,
  });
  useDrag(onDrag);
  const movable = stepsOf(draft).some((s) => s.actions.some((a) => a.adds.length + a.moves.length > 0));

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
    <div className="relative h-full min-h-0 overflow-hidden" data-testid="editor-stage">
      <MeshCanvas
        parts={assembly.parts}
        assembly={assembly.scene}
        background={stage.background}
        lighting={stage.lighting}
        tools={{ ...stage.tools, grid: false }}
        plateSize={stage.plateSize}
        fitSignal={stage.fitSignal}
        apiRef={stage.viewerApiRef}
        onStats={stage.onStats}
        onPartLoaded={noop}
        onExplodeModeChange={noop}
        onCameraPresetClear={noop}
        hasCoverThumbnail={false}
      />
      <div className="pointer-events-none absolute inset-x-3 top-3 flex items-start justify-between gap-2">
        <p className="min-w-0 rounded-lg border border-border bg-card/95 px-2.5 py-1.5 text-xs">
          {movable ? t("guideEditor.dragHint") : t("guideEditor.orbitHint")}
        </p>
        <Button
          type="button"
          variant="outline"
          className="pointer-events-auto"
          onClick={() => {
            playback.setCameraOwned(false);
            stage.onFit();
          }}
        >
          <RotateCcwIcon />
          {t("guideEditor.resetView")}
        </Button>
      </div>
      <div className="absolute inset-x-3 bottom-3">
        <PlaybackBar editor playback={playback} actions={actions} />
      </div>
    </div>
  );
}

const noop = () => {};
