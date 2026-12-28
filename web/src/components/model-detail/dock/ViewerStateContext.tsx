/** What the viewer shows, held by the model page so any dock panel can drive it:
 * the saved assembly's view state and guide playback. Its own context, so a
 * slider move doesn't re-render the other panels. */
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";

import { useAssembly } from "@/api/assemblies";
import { useGuide } from "@/api/guides";
import { useAssemblyView } from "@/components/viewer/assembly/useAssemblyView";
import { flattenGuide } from "@/components/viewer/guide/guideMath";
import { createGuidePlayback } from "@/components/viewer/guide/playback";
import { useGuideScene } from "@/components/viewer/guide/useGuideScene";
import { useModelDetail } from "./ModelDetailContext";
import { ViewerStateContext } from "./viewerState";

export function ViewerStateProvider({ children }: { children: React.ReactNode }) {
  const { model, studio } = useModelDetail();
  const revisionId = model.current_revision?.id;
  const saved = useAssembly(revisionId);
  // Another model or file set starts afresh.
  const resetKey = `${model.id}:${studio.glbable.map((file) => file.id).join(",")}`;
  const base = useAssemblyView(saved.data, model.current_revision?.files ?? [], undefined, resetKey);

  const [playback] = useState(createGuidePlayback);
  const snapshot = useSyncExternalStore(playback.subscribe, playback.getSnapshot);
  const active = snapshot.actionId !== null;
  const query = useGuide(active && !snapshot.draft ? revisionId : undefined);
  const guide = snapshot.draft ?? query.data;
  const actions = useMemo(() => flattenGuide(guide), [guide]);
  const assembly = useGuideScene(base, actions, playback, snapshot);

  // Playing an action brings the saved assembly on stage.
  useEffect(() => {
    playback.setOnShow(studio.onSelectSaved);
    return () => playback.setOnShow(null);
  }, [playback, studio.onSelectSaved]);
  useEffect(() => {
    return () => {
      playback.stop();
      playback.setDraft(null);
    };
  }, [playback, revisionId]);

  const value = { assembly, assemblyLoading: saved.isLoading, playback, actions };
  return <ViewerStateContext.Provider value={value}>{children}</ViewerStateContext.Provider>;
}
