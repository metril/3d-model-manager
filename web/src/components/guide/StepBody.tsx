import { useMemo, type ComponentProps } from "react";
import { useTranslation } from "react-i18next";

import { useGuideSteps } from "@/api/guides";
import { StepDetails } from "@/components/guide/StepDetails";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

/** One step's content, fetched when shown; the next one's comes with it. */
export function StepBody({
  revisionId,
  stepId,
  nextId,
  ...details
}: { revisionId: number; stepId: string; nextId?: string } & Omit<ComponentProps<typeof StepDetails>, "step">) {
  const { t } = useTranslation();
  const ids = useMemo(() => [stepId, nextId], [stepId, nextId]);
  const { steps, isError, retry } = useGuideSteps(revisionId, ids);
  const step = steps.get(stepId);
  if (step) return <StepDetails step={step} {...details} />;
  if (!isError) return <Skeleton className="h-24 w-full" />;
  return (
    <div className="flex items-center gap-2 text-sm text-destructive">
      {t("guidePage.loadError")}
      <Button type="button" variant="outline" size="sm" onClick={retry}>
        {t("common.retry")}
      </Button>
    </div>
  );
}
