import { useTranslation } from "react-i18next";

import { useGuideProgress, useGuideTick } from "@/api/guides";
import type { GuideStep } from "@/api/types";
import { Checkbox } from "@/components/ui/checkbox";

export function StepTick({ revisionId, step }: { revisionId: number; step: GuideStep }) {
  const { t } = useTranslation();
  const progress = useGuideProgress(revisionId);
  const tick = useGuideTick(revisionId);
  return (
    <Checkbox
      aria-label={t("guidePage.stepDone", { name: step.title })}
      checked={progress.data?.step.includes(step.id) ?? false}
      disabled={!progress.data}
      onCheckedChange={(done) => tick.mutate({ kind: "step", id: step.id, done: done === true })}
    />
  );
}
