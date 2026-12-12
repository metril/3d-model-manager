/** Settings -> Schedules: app time zone + one compact list of maintenance jobs. */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { LockIcon, PencilIcon } from "lucide-react";

import { ApiError } from "@/api/client";
import { useAuth } from "@/api/auth";
import { useSaveJob, useSaveTimezone, useSchedules } from "@/api/schedules";
import type { ScheduleJob } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";

import { formatInZone, scheduleSummary } from "./format";
import { JobDialog } from "./JobDialog";
import { TimezonePicker } from "./TimezonePicker";

const errText = (e: unknown, fb: string) => (e instanceof ApiError ? e.detail : fb);
/** One column template for every job row: name | schedule | next run | controls. */
const ROW = "grid items-center gap-x-4 gap-y-1 px-4 py-3 md:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_minmax(0,1.2fr)_5.5rem]";

export function SchedulesCard() {
  const { t } = useTranslation();
  const isAdmin = useAuth().can("admin");
  const q = useSchedules();
  const tz = useSaveTimezone();
  const saveJob = useSaveJob();
  const [editing, setEditing] = useState<string | null>(null);
  if (!isAdmin) return null;
  if (q.isLoading) return <Skeleton className="h-96 w-full rounded-xl" />;
  if (!q.data) return null;
  const { timezone, jobs } = q.data;
  const job = jobs.find((j) => j.id === editing);

  const toggle = (j: ScheduleJob, enabled: boolean) =>
    saveJob.mutate(
      { id: j.id, body: { enabled } },
      { onError: (e) => toast.error(errText(e, t("schedules.saveFailed"))) },
    );

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("schedules.title")}</CardTitle>
        <CardDescription>{t("schedules.desc")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 px-0">
        <div className="flex flex-col gap-1.5 px-4 sm:flex-row sm:items-center sm:gap-4">
          <Label className="sm:w-40">{t("schedules.tz.label")}</Label>
          <TimezonePicker
            value={timezone.timezone}
            serverDefault={timezone.server_default}
            disabled={tz.isPending}
            onChange={(v) =>
              tz.mutate(v, {
                onSuccess: () => toast.success(t("schedules.tz.saved")),
                onError: (e) => toast.error(errText(e, t("schedules.tz.failed"))),
              })
            }
          />
          <span className="text-xs text-muted-foreground" data-testid="tz-effective">
            {t("schedules.tz.using", { tz: timezone.effective })}
          </span>
        </div>
        <ul className="divide-y border-y" data-testid="schedule-list">
          <li className={`${ROW} hidden py-2 text-xs font-medium text-muted-foreground md:grid`} aria-hidden>
            <span>{t("schedules.col.job")}</span>
            <span>{t("schedules.col.schedule")}</span>
            <span>{t("schedules.col.next")}</span>
            <span />
          </li>
          {jobs.map((j) => (
            <li key={j.id} className={ROW} data-testid={`job-${j.id}`}>
              <div className="min-w-0">
                <div className="truncate text-sm font-medium">{t(`schedules.jobs.${j.id}.name`)}</div>
                <div className="truncate text-xs text-muted-foreground">{t(`schedules.jobs.${j.id}.desc`)}</div>
              </div>
              <div className="text-sm">{scheduleSummary(t, j)}</div>
              <div className="min-w-0 text-sm">
                <div className="truncate">
                  {j.running ? t("schedules.running") : j.enabled && j.next_run ? formatInZone(j.next_run, timezone.effective) : t("schedules.off")}
                </div>
                {j.last_status === "error" ? (
                  <div className="truncate text-xs text-destructive" title={j.last_result ?? undefined}>
                    {t("schedules.lastFailed")}
                  </div>
                ) : null}
              </div>
              <div className="flex items-center justify-end gap-2">
                {j.always_on ? (
                  <LockIcon className="size-4 text-muted-foreground" aria-label={t("schedules.alwaysOn")} />
                ) : (
                  <Switch
                    checked={j.enabled}
                    disabled={saveJob.isPending}
                    onCheckedChange={(v) => toggle(j, v)}
                    aria-label={t("schedules.enableJob", { job: t(`schedules.jobs.${j.id}.name`) })}
                  />
                )}
                <Button
                  type="button"
                  size="icon"
                  variant="ghost"
                  aria-label={t("schedules.editJob", { job: t(`schedules.jobs.${j.id}.name`) })}
                  onClick={() => setEditing(j.id)}
                >
                  <PencilIcon className="size-4" />
                </Button>
              </div>
            </li>
          ))}
        </ul>
      </CardContent>
      {job ? <JobDialog key={job.id} job={job} zone={timezone.effective} onClose={() => setEditing(null)} /> : null}
    </Card>
  );
}
