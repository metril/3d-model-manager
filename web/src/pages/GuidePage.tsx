/** The assembly guide on its own page: one step at a time beside a large 3D
 * stage, for building along. */
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, getRouteApi } from "@tanstack/react-router";
import { ArrowLeftIcon, ChevronLeftIcon, ChevronRightIcon, CircleCheckIcon, CircleIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useGuideOutline, useGuideProgress, useGuideTick, useResetGuideProgress } from "@/api/guides";
import { useModel } from "@/api/library";
import type { GuideOutline, ModelDetail } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { AddToProjectButton } from "@/components/guide/AddToProjectButton";
import { CommentsButton } from "@/components/guide/comments/CommentsButton";
import { EditGuideButton } from "@/components/guide/EditGuideButton";
import { GuideNotes } from "@/components/guide/GuideNotes";
import { GuideWarnings } from "@/components/guide/GuideWarnings";
import { PartsCsvButton } from "@/components/guide/PartsCsvButton";
import { PrintGuideLink } from "@/components/guide/PrintGuideLink";
import { PartsList } from "@/components/guide/PartsList";
import { StepBody } from "@/components/guide/StepBody";
import { ViewerStateProvider } from "@/components/model-detail/dock/ViewerStateContext";
import { useGuideState, useViewerState } from "@/components/model-detail/dock/viewerState";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ViewerStage } from "@/components/viewer/ViewerStage";
import { PlaybackBar } from "@/components/viewer/guide/PlaybackBar";
import { useViewerScene } from "@/components/viewer/useViewerScene";
import { glbFiles } from "@/components/viewer/viewable";
import { useMediaQuery } from "@/lib/useMediaQuery";
import { useWakeLock } from "@/lib/useWakeLock";
import { cn } from "@/lib/utils";

const routeApi = getRouteApi("/authenticated/models/$slug/guide");

export function GuidePage() {
  const { slug } = routeApi.useParams();
  const { t } = useTranslation();
  const modelQuery = useModel(slug);
  const model = modelQuery.data;
  const guideQuery = useGuideOutline(model?.current_revision?.id);
  const glbable = useMemo(() => (model ? glbFiles(model) : []), [model]);
  useWakeLock();

  if (modelQuery.isLoading || guideQuery.isLoading) return <Skeleton className="h-64 w-full" />;
  const guide = guideQuery.data;
  if (!model || !guide) {
    return (
      <div className="flex flex-col items-start gap-3 text-sm">
        <p className="text-muted-foreground">
          {modelQuery.isError || guideQuery.isError ? t("guidePage.loadError") : t("guidePage.none")}
        </p>
        {model && guide === null && <EditGuideButton model={model} create />}
        <BackLink slug={slug} />
      </div>
    );
  }

  return (
    <ViewerStateProvider key={model.id} model={model} glbable={glbable}>
      <Reader model={model} guide={guide} />
    </ViewerStateProvider>
  );
}

function BackLink({ slug }: { slug: string }) {
  const { t } = useTranslation();
  return (
    <Button asChild variant="outline" className="h-10">
      <Link to="/models/$slug" params={{ slug }}>
        <ArrowLeftIcon />
        {t("guidePage.back")}
      </Link>
    </Button>
  );
}

function Stage({ model }: { model: ModelDetail }) {
  const wide = useMediaQuery("(min-width: 640px)", true);
  const { assembly } = useViewerState();
  const glbable = useMemo(() => glbFiles(model), [model]);
  const { stageProps } = useViewerScene({
    slug: model.slug,
    files: glbable,
    // Reads and writes none of the model page's viewer preferences.
    persist: false,
    rememberAssembly: true,
    defaultAllChecked: true,
    profilesHidden: true,
  });
  return <ViewerStage {...stageProps} assembly={assembly} variant="window" showWindowButtons={false} externalPlayback footer={false} compact={!wide} />;
}

function Bar() {
  const { playback, actions } = useViewerState();
  return <PlaybackBar large playback={playback} actions={actions} />;
}

function Reader({ model, guide }: { model: ModelDetail; guide: GuideOutline }) {
  const { t } = useTranslation();
  const { step: wanted } = routeApi.useSearch();
  const navigate = routeApi.useNavigate();
  // Not the whole viewer state: an action change renders none of the page.
  const { hasAssembly: hasStage, assemblyLoading, playback } = useGuideState();
  const progress = useGuideProgress(guide.revision_id);
  const tick = useGuideTick(guide.revision_id);
  const reset = useResetGuideProgress(guide.revision_id);
  const [view, setView] = useState("steps");

  const steps = useMemo(() => guide.sections.flatMap((section) => section.steps.map((step) => ({ section, step }))), [guide]);
  const at = Math.max(0, steps.findIndex((s) => s.step.id === wanted));
  const current = steps[at];
  const stepId = current?.step.id;

  const go = useMemo(
    () => (id: string) => {
      setView("steps");
      void navigate({ search: { step: id }, replace: true });
    },
    [navigate],
  );

  // Playing into another step (the bar's Next) turns the page too.
  const shownStep = useRef(stepId);
  useLayoutEffect(() => {
    shownStep.current = stepId;
  });
  useEffect(() => {
    let last = playback.getSnapshot().actionId;
    return playback.subscribe(() => {
      const next = playback.getSnapshot().actionId;
      if (next === last) return;
      last = next;
      const owner = steps.find((s) => s.step.actions.includes(next ?? ""));
      if (owner && owner.step.id !== shownStep.current) go(owner.step.id);
    });
  }, [playback, steps, go]);

  // A new step plays from its first action.
  useEffect(() => {
    if (!hasStage) return;
    const ids = steps.find((s) => s.step.id === stepId)?.step.actions ?? [];
    if (ids.includes(playback.getSnapshot().actionId ?? "")) return;
    if (ids.length) playback.show(ids[0]);
    else playback.stop();
  }, [hasStage, stepId, steps, playback]);

  const previous = steps[at - 1]?.step.id;
  const next = steps[at + 1]?.step.id;
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
      // Sliders, fields, tabs and dialogs use the arrows themselves.
      if ((event.target as Element).closest?.('input,textarea,select,[role="slider"],[role="tablist"],[role="dialog"]')) return;
      const to = event.key === "ArrowLeft" ? previous : event.key === "ArrowRight" ? next : undefined;
      if (to) go(to);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [previous, next, go]);

  const done = stepId !== undefined && (progress.data?.step.includes(stepId) ?? false);
  const staged = hasStage || assemblyLoading;

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <header className="flex flex-wrap items-center gap-2">
        <BackLink slug={model.slug} />
        {/* A row of its own on a phone, where the buttons fill the first. */}
        <div className="flex min-w-0 flex-1 items-center gap-2 max-sm:order-last max-sm:basis-full">
          <h1 className="min-w-0 flex-1 truncate text-lg font-semibold" title={model.name}>
            {model.name}
          </h1>
          <CommentsButton revisionId={guide.revision_id} count={guide.open_comments} onStep={go} large />
        </div>
        <EditGuideButton model={model} large />
        <PrintGuideLink slug={model.slug} large />
        <ConfirmDialog
          trigger={
            <Button type="button" variant="outline" className="h-10 max-sm:ml-auto">
              {t("guidePage.startOver")}
            </Button>
          }
          title={t("guidePage.startOverTitle")}
          description={t("guidePage.startOverBody")}
          confirmLabel={t("guidePage.startOver")}
          destructive
          onConfirm={() => {
            reset.mutate();
            if (steps[0]) go(steps[0].step.id);
          }}
        />
      </header>

      <div className={cn("grid min-w-0 gap-4", staged ? "lg:grid-cols-[minmax(0,1fr)_24rem]" : "mx-auto w-full max-w-2xl")}>
        {staged && (
          // Stays in view while the text scrolls under it.
          <div className="sticky -top-6 z-10 flex h-[52svh] min-h-80 min-w-0 flex-col gap-2 bg-background py-1 lg:top-0 lg:h-[calc(100svh-13rem)] lg:self-start">
            <Stage model={model} />
            {/* Its height is kept while nothing plays, so the stage never resizes. */}
            <div className={steps.some((s) => s.step.actions.length) ? "h-24 shrink-0" : "hidden"}>
              <Bar />
            </div>
          </div>
        )}

        <Tabs value={view} onValueChange={setView} className="min-w-0">
          <TabsList className="w-full group-data-horizontal/tabs:h-11">
            <TabsTrigger value="steps">{t("guidePage.steps")}</TabsTrigger>
            <TabsTrigger value="parts">{t("guidePage.parts")}</TabsTrigger>
            {guide.notes.length > 0 && <TabsTrigger value="notes">{t("guidePage.notes")}</TabsTrigger>}
          </TabsList>

          <TabsContent value="steps" className="min-w-0 space-y-3">
            {current ? (
              <>
                <div>
                  <p className="text-xs break-words text-muted-foreground">
                    {t("guidePage.stepOf", { n: at + 1, total: steps.length })} · {current.section.title}
                  </p>
                  <div className="flex items-start gap-2">
                    <h2 className="min-w-0 flex-1 text-base font-semibold break-words">{current.step.title}</h2>
                    <CommentsButton
                      key={current.step.id}
                      revisionId={guide.revision_id}
                      stepId={current.step.id}
                      count={current.step.open_comments}
                      large
                    />
                  </div>
                </div>
                <StepBody
                  large
                  revisionId={guide.revision_id}
                  stepId={current.step.id}
                  nextId={next}
                  guide={guide}
                  files={model.current_revision?.files ?? []}
                  playback={hasStage ? playback : undefined}
                />
              </>
            ) : (
              <p className="text-muted-foreground">{t("guidePage.noSteps")}</p>
            )}
          </TabsContent>
          <TabsContent value="parts" className="min-w-0 space-y-4">
            <div className="flex justify-end gap-2">
              <AddToProjectButton guide={guide} />
              <PartsCsvButton revisionId={guide.revision_id} />
            </div>
            <GuideWarnings guide={guide} />
            <PartsList model={model} guide={guide} onStep={go} />
          </TabsContent>
          <TabsContent value="notes" className="min-w-0 space-y-4">
            <GuideNotes notes={guide.notes} />
          </TabsContent>
        </Tabs>
      </div>

      {current && view === "steps" && (
        <nav className="sticky -bottom-6 z-10 -mx-2 grid grid-cols-3 gap-2 border-t border-border bg-background px-2 py-2">
          <Button type="button" variant="outline" className="h-12" disabled={!previous} onClick={() => previous && go(previous)}>
            <ChevronLeftIcon />
            {t("guidePage.previous")}
          </Button>
          <Button
            type="button"
            variant="outline"
            className="h-12"
            aria-pressed={done}
            disabled={!progress.data}
            onClick={() => tick.mutate({ kind: "step", id: current.step.id, done: !done })}
          >
            {done ? <CircleCheckIcon className="text-primary" /> : <CircleIcon />}
            {t("guidePage.done")}
          </Button>
          <Button type="button" className="h-12" disabled={!next} onClick={() => next && go(next)}>
            {t("guidePage.next")}
            <ChevronRightIcon />
          </Button>
        </nav>
      )}
    </div>
  );
}
