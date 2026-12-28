import { memo, useCallback, useMemo } from "react";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";

import { useGuideProgress, useGuideTick } from "@/api/guides";
import type { FileOut, GuideOutline, GuideStepSummary, ModelDetail } from "@/api/types";
import { CommentsButton } from "@/components/guide/comments/CommentsButton";
import { EditGuideButton } from "@/components/guide/EditGuideButton";
import { GuideCard } from "@/components/guide/GuideCard";
import { GuideNotes } from "@/components/guide/GuideNotes";
import { GuideWarnings } from "@/components/guide/GuideWarnings";
import { LazyContent } from "@/components/guide/LazyContent";
import { StepBody } from "@/components/guide/StepBody";
import { PrintGuideLink } from "@/components/guide/PrintGuideLink";
import { StepTick } from "@/components/guide/StepTick";
import { useGuideState } from "@/components/model-detail/dock/viewerState";
import { Button } from "@/components/ui/button";
import type { GuidePlayback } from "@/components/viewer/guide/playback";

export function AssemblyGuideCard({ model }: { model: ModelDetail }) {
  const { t } = useTranslation();

  return (
    <GuideCard
      model={model}
      title={t("mdPanels.assemblyGuide")}
      action={() => (
        <div className="flex flex-wrap justify-end gap-2">
          <EditGuideButton model={model} />
          <PrintGuideLink slug={model.slug} />
          <Button asChild variant="outline" size="sm">
            <Link to="/models/$slug/guide" params={{ slug: model.slug }}>
              {t("guidePage.open")}
            </Link>
          </Button>
        </div>
      )}
      empty={<EditGuideButton model={model} create />}
    >
      {(guide) => <Steps guide={guide} files={model.current_revision?.files ?? NO_FILES} />}
    </GuideCard>
  );
}

const NO_FILES: FileOut[] = [];

function Steps({ guide, files }: { guide: GuideOutline; files: FileOut[] }) {
  const { hasAssembly, playback } = useGuideState();
  const progress = useGuideProgress(guide.revision_id);
  const { mutate } = useGuideTick(guide.revision_id);
  const done = useMemo(() => new Set(progress.data?.step), [progress.data]);
  const onTick = useCallback((id: string, done: boolean) => mutate({ kind: "step", id, done }), [mutate]);
  const nextIds = useMemo(() => {
    const ids = guide.sections.flatMap((s) => s.steps.map((step) => step.id));
    return new Map(ids.map((id, i) => [id, ids[i + 1]]));
  }, [guide]);

  return (
    <>
      {/* Not in the header: a narrow panel would break its title. */}
      <div className="flex justify-end">
        <CommentsButton revisionId={guide.revision_id} count={guide.open_comments} />
      </div>
      <GuideWarnings guide={guide} />
      {guide.sections.map((section) => (
        <section key={section.id} className="min-w-0 space-y-3">
          <h3 className="text-sm font-semibold break-words">{section.title}</h3>
          {section.steps.map((step) => (
            <StepRow
              key={step.id}
              guide={guide}
              step={step}
              nextId={nextIds.get(step.id)}
              files={files}
              playback={hasAssembly ? playback : undefined}
              done={done.has(step.id)}
              disabled={!progress.data}
              onTick={onTick}
            />
          ))}
        </section>
      ))}
      <GuideNotes notes={guide.notes} />
    </>
  );
}

const StepRow = memo(function StepRow({
  guide,
  step,
  nextId,
  files,
  playback,
  done,
  disabled,
  onTick,
}: {
  guide: GuideOutline;
  step: GuideStepSummary;
  nextId?: string;
  files: FileOut[];
  playback?: GuidePlayback;
  done: boolean;
  disabled: boolean;
  onTick: (id: string, done: boolean) => void;
}) {
  return (
    <div className="min-w-0 space-y-2 border-t border-border pt-2 [contain-intrinsic-size:auto_8rem] [content-visibility:auto]">
      <div className="flex items-start gap-2">
        <span className="flex h-5 items-center">
          <StepTick title={step.title} checked={done} disabled={disabled} onChange={(next) => onTick(step.id, next)} />
        </span>
        <h4 className="min-w-0 flex-1 text-sm font-medium break-words">{step.title}</h4>
        <CommentsButton revisionId={guide.revision_id} stepId={step.id} count={step.open_comments} />
      </div>
      <LazyContent>
        <StepBody
          revisionId={guide.revision_id}
          stepId={step.id}
          nextId={nextId}
          guide={guide}
          files={files}
          playback={playback}
        />
      </LazyContent>
    </div>
  );
});
