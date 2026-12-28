import { useSyncExternalStore } from "react";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";

import type { ModelDetail } from "@/api/types";
import { EditGuideButton } from "@/components/guide/EditGuideButton";
import { GuideCard } from "@/components/guide/GuideCard";
import { GuideNotes } from "@/components/guide/GuideNotes";
import { GuideWarnings } from "@/components/guide/GuideWarnings";
import { StepDetails } from "@/components/guide/StepDetails";
import { StepTick } from "@/components/guide/StepTick";
import { useViewerState } from "@/components/model-detail/dock/viewerState";
import { Button } from "@/components/ui/button";

export function AssemblyGuideCard({ model }: { model: ModelDetail }) {
  const { t } = useTranslation();
  const { assembly, playback } = useViewerState();
  const { actionId } = useSyncExternalStore(playback.subscribe, playback.getSnapshot);

  return (
    <GuideCard
      model={model}
      title={t("mdPanels.assemblyGuide")}
      action={
        <div className="flex gap-2">
          <EditGuideButton model={model} />
          <Button asChild variant="outline" size="sm">
            <Link to="/models/$slug/guide" params={{ slug: model.slug }}>
              {t("guidePage.open")}
            </Link>
          </Button>
        </div>
      }
      empty={<EditGuideButton model={model} create />}
    >
      {(guide) => (
        <>
          <GuideWarnings guide={guide} />
          {guide.sections.map((section) => (
            <section key={section.id} className="min-w-0 space-y-3">
              <h3 className="text-sm font-semibold break-words">{section.title}</h3>
              {section.steps.map((step) => (
                <div key={step.id} className="min-w-0 space-y-2 border-t border-border pt-2">
                  <div className="flex items-start gap-2">
                    <span className="flex h-5 items-center">
                      <StepTick revisionId={guide.revision_id} step={step} />
                    </span>
                    <h4 className="min-w-0 text-sm font-medium break-words">{step.title}</h4>
                  </div>
                  <StepDetails
                    guide={guide}
                    step={step}
                    files={model.current_revision?.files ?? []}
                    actionId={actionId}
                    onAction={assembly ? (id) => playback.show(id) : undefined}
                  />
                </div>
              ))}
            </section>
          ))}
          <GuideNotes notes={guide.notes} />
        </>
      )}
    </GuideCard>
  );
}
