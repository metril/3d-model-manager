/** Settings -> Storage -> leftover records (orphaned blob rows): counts, next run, clean up now.
 * The schedule and keep time are edited under Settings -> Schedules. */
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useCleanupLeftoverBlobs, useLeftoverBlobs } from "@/api/archives";
import { useAuth } from "@/api/auth";
import { ApiError } from "@/api/client";
import { useSchedules } from "@/api/schedules";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";

export function LeftoverBlobsCard() {
  const { t } = useTranslation();
  const isAdmin = useAuth().can("admin");
  const q = useLeftoverBlobs(isAdmin); // admin-only endpoints: never poll them as anyone else
  const sched = useSchedules(isAdmin);
  const run = useCleanupLeftoverBlobs();
  if (!isAdmin || !q.data) return null;
  const s = q.data;
  const job = sched.data?.jobs?.find((j) => j.id === "blob_sweep");
  const keep = job?.fields[0]?.value;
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
          <span className="text-sm text-muted-foreground" data-testid="leftover-split">
            {t("archiveX.leftovers.split", { ready: s.ready, recent: s.recent })}
          </span>
          <Button
            variant="outline"
            disabled={run.isPending || Boolean(s.error)}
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
        {s.error ? (
          <p role="alert" className="text-xs text-destructive" data-testid="leftover-error">
            {s.error}
          </p>
        ) : null}
        <p className="text-xs text-muted-foreground" data-testid="leftover-stats">
          {s.last_run_at
            ? t("archiveX.leftovers.lastRun", { when: formatDateTime(s.last_run_at), count: s.last_deleted })
            : t("archiveX.leftovers.neverRun")}
        </p>
        <p className="text-xs text-muted-foreground" data-testid="leftover-next">
          {job?.enabled && job.next_run
            ? t("archiveX.leftovers.next", { when: formatDateTime(job.next_run, { timeZone: sched.data?.timezone.effective ?? "UTC", zoneName: true }), tz: sched.data?.timezone.effective })
            : t("archiveX.leftovers.scheduleOff")}
          {keep ? ` · ${t("archiveX.leftovers.keep", { hours: keep })}` : ""}
          {" · "}
          <Link to="." search={{ tab: "schedules" }} className="text-primary underline-offset-2 hover:underline">
            {t("archiveX.leftovers.edit")}
          </Link>
        </p>
      </CardContent>
    </Card>
  );
}
