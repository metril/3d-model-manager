/** What the viewer shows, held by the model page so any dock panel can drive it:
 * the saved assembly's view state and guide playback. Its own context, so a
 * slider move doesn't re-render the other panels. */
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";

import { useAssembly, useColorPick } from "@/api/assemblies";
import { useAuth } from "@/api/auth";
import { canEditModel } from "@/components/model-detail/permissions";
import { useGuideMotion, useGuideOutline } from "@/api/guides";
import { useAssemblyView } from "@/components/viewer/assembly/useAssemblyView";
import { flattenOutline } from "@/components/viewer/guide/guideMath";
import type { FileOut, ModelDetail } from "@/api/types";
import { createGuidePlayback } from "@/components/viewer/guide/playback";
import { useGuideScene } from "@/components/viewer/guide/useGuideScene";
import { drawnKit } from "@/components/viewer/guide/hardware";
import { GuideStateContext, ViewerStateContext, type GuideStateValue } from "./viewerState";


const NO_COMPONENTS: GuideStateValue["components"] = [];
export function ViewerStateProvider({
  model,
  glbable,
  onShow,
  children,
}: {
  model: ModelDetail;
  /** The files the viewer can draw. */
  glbable: FileOut[];
  /** Brings the saved assembly on stage. */
  onShow?: () => void;
  children: React.ReactNode;
}) {
  const revisionId = model.current_revision?.id;
  const saved = useAssembly(revisionId);
  // Another model or file set starts afresh.
  const resetKey = `${model.id}:${glbable.map((file) => file.id).join(",")}`;
  const outline = useGuideOutline(saved.data ? revisionId : undefined).data;
  const auth = useAuth();
  const pick = useColorPick(revisionId, canEditModel(auth, model));
  const base = useAssemblyView(saved.data, model.current_revision?.files ?? [], undefined, resetKey, outline?.parts, pick);

  const [playback] = useState(createGuidePlayback);
  const snapshot = useSyncExternalStore(playback.subscribe, playback.getSnapshot);
  const active = snapshot.actionId !== null;
  const saving = active && !snapshot.draft;
  const motion = useGuideMotion(revisionId, saving);
  const { draft } = snapshot;
  const actions = useMemo(
    () => draft ?? flattenOutline(outline, motion.actions),
    [draft, outline, motion.actions],
  );
  useEffect(() => playback.setRetry(motion.retry), [playback, motion.retry]);
  const items = draft ? snapshot.draftItems : outline?.items;
  const kit = useMemo(() => drawnKit(items ?? undefined), [items]);
  const assembly = useGuideScene(base, actions, playback, snapshot, kit);

  // Playing an action brings the saved assembly on stage.
  useEffect(() => {
    playback.setOnShow(onShow ?? null);
    return () => playback.setOnShow(null);
  }, [playback, onShow]);
  useEffect(() => {
    return () => {
      playback.stop();
      playback.setDraft(null);
    };
  }, [playback, revisionId]);

  const value = { assembly, assemblyLoading: saved.isLoading, playback, actions };
  const hasAssembly = assembly !== null;
  const components = assembly?.doc.components ?? NO_COMPONENTS;
  const assemblyLoading = saved.isLoading;
  const guideState = useMemo(
    () => ({ playback, hasAssembly, assemblyLoading, components }),
    [playback, hasAssembly, assemblyLoading, components],
  );
  return (
    <ViewerStateContext.Provider value={value}>
      <GuideStateContext.Provider value={guideState}>{children}</GuideStateContext.Provider>
    </ViewerStateContext.Provider>
  );
}
