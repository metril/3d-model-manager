/** Settings -> Storage -> leftover records (orphaned blob rows): count, last run, clean up now. */
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useCleanupLeftoverBlobs, useLeftoverBlobs } from "@/api/archives";
import { useAuth } from "@/api/auth";
import { ApiError } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";

export function LeftoverBlobsCard() {
  const { t } = useTranslation();
  const isAdmin = useAuth().can("admin");
  const q = useLeftoverBlobs();
  const run = useCleanupLeftoverBlobs();
  if (!isAdmin || !q.data) return null;
  const s = q.data;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("archiveX.leftovers.title")}</CardTitle>
        <CardDescription>{t("archiveX.leftovers.desc")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-sm" data-testid="leftover-count">
            {t("archiveX.leftovers.count", { count: s.count })}
          </span>
          <Button
            variant="outline"
            disabled={run.isPending}
            onClick={() =>
              run.mutate(undefined, {
                onSuccess: (r) =>
                  toast.success(
                    t("archiveX.leftovers.done", { count: r.deleted }) +
                      (r.skipped > 0 ? ` · ${t("archiveX.leftovers.skipped", { n: r.skipped })}` : ""),
                  ),
                onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("archiveX.leftovers.failed")),
              })
            }
          >
            {t("archiveX.leftovers.run")}
          </Button>
        </div>
        <p className="text-xs text-muted-foreground" data-testid="leftover-stats">
          {s.last_run_at
            ? t("archiveX.leftovers.lastRun", { when: formatDateTime(s.last_run_at), count: s.last_deleted })
            : t("archiveX.leftovers.neverRun")}
        </p>
      </CardContent>
    </Card>
  );
}
