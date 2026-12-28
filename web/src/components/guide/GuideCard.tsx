/** Frame of the two guide dock panels: loading, none, or the guide. */
import type { ReactNode } from "react";
import { BookOpenIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useGuideOutline } from "@/api/guides";
import type { GuideOutline, ModelDetail } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";

export function GuideCard({
  model,
  title,
  action,
  empty,
  children,
}: {
  model: ModelDetail;
  title: string;
  action?: (guide: GuideOutline) => ReactNode;
  /** Under "no guide yet". */
  empty?: ReactNode;
  children: (guide: GuideOutline) => ReactNode;
}) {
  const { t } = useTranslation();
  const query = useGuideOutline(model.current_revision?.id);
  const guide = query.data;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        {guide && action && <CardAction>{action(guide)}</CardAction>}
      </CardHeader>
      <CardContent className="min-w-0 space-y-4">
        {guide ? (
          children(guide)
        ) : query.isLoading ? (
          <Skeleton className="h-24 w-full" />
        ) : guide === undefined && query.isError ? (
          <div className="flex flex-col items-start gap-2 text-sm">
            <p className="text-destructive">{t("guidePage.loadError")}</p>
            <Button type="button" variant="outline" size="sm" onClick={() => void query.refetch()}>
              {t("common.retry")}
            </Button>
          </div>
        ) : (
          <EmptyState icon={BookOpenIcon} title={t("guidePage.none")} action={empty} className="py-4" />
        )}
      </CardContent>
    </Card>
  );
}
