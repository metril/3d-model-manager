import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { useRunJob, useSaveJob } from "@/api/schedules";
import type { ScheduleJob, ScheduleJobIn } from "@/api/types";
import { Button } from "@/components/ui/button";
import { DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { SwitchRow } from "@/components/ui/switch-row";
import { cn } from "@/lib/utils";

import { formatDateTime } from "@/lib/format";

import { joinEvery, rangeText, splitEvery, weekdayName, type EveryUnit } from "./format";

const errText = (e: unknown, fb: string) => (e instanceof ApiError ? e.detail : fb);

type Unit = "days" | "hours";
const toUnit = (n: number, u: Unit) => (u === "days" ? n / 24 : n);

export function JobDialog({ job, zone, onClose }: { job: ScheduleJob; zone: string; onClose: () => void }) {
  const { t } = useTranslation();
  // The values this form was opened with: the draft is compared to THIS, never to the live job,
  // so a refetch while the dialog is open cannot turn an untouched field into a stale write.
  const [base] = useState(job);
  // Stored values that are invalid show their default here; saving must send them so they get repaired.
  const repair = Boolean(base.error);
  const save = useSaveJob();
  const run = useRunJob();
  const [enabled, setEnabled] = useState(base.enabled);
  const [days, setDays] = useState(base.days);
  const [time, setTime] = useState(base.time);
  const ev = splitEvery(base.every_min);
  const [everyN, setEveryN] = useState(String(ev.n));
  const [everyUnit, setEveryUnit] = useState<EveryUnit>(ev.unit);
  // Hour-based fields (keep time) can be edited in days when they divide evenly.
  const [vals, setVals] = useState(() =>
    Object.fromEntries(
      base.fields.map((f) => [f.key, { n: String(f.unit === "hours" && f.value >= 48 && f.value % 24 === 0 ? f.value / 24 : f.value), unit: (f.unit === "hours" && f.value >= 48 && f.value % 24 === 0 ? "days" : f.unit) as Unit }]),
    ),
  );

  const everyMin = joinEvery(Number(everyN), everyUnit);
  const everyOk =
    job.kind !== "interval" || (Number.isInteger(Number(everyN)) && everyMin >= job.min_every && everyMin <= job.max_every);
  const daysOk = job.kind !== "daily" || days.length > 0;
  const timeOk = job.kind !== "daily" || /^([01]\d|2[0-3]):[0-5]\d$/.test(time);
  const fieldHours = (f: ScheduleJob["fields"][number]) => {
    const v = vals[f.key];
    const n = Number(v.n);
    return f.unit === "hours" && v.unit === "days" ? n * 24 : n;
  };
  const fieldOk = (f: ScheduleJob["fields"][number]) => {
    const n = fieldHours(f);
    return vals[f.key].n.trim() !== "" && Number.isInteger(n) && n >= f.min && n <= f.max;
  };
  const valid = everyOk && daysOk && timeOk && job.fields.every(fieldOk);
  const changedField = (f: ScheduleJob["fields"][number]) =>
    repair || fieldHours(f) !== base.fields.find((b) => b.key === f.key)?.value;
  const dirty =
    repair ||
    enabled !== base.enabled ||
    time !== base.time ||
    days.join() !== base.days.join() ||
    (job.kind === "interval" && everyMin !== base.every_min) ||
    job.fields.some(changedField);

  // Send only what changed, so an old form of a shared setting cannot overwrite a newer value.
  const body = (): ScheduleJobIn => {
    const out: ScheduleJobIn = {};
    if (!job.always_on && (repair || enabled !== base.enabled)) out.enabled = enabled;
    if (job.kind === "daily") {
      if (repair || days.join() !== base.days.join()) out.days = days;
      if (repair || time !== base.time) out.time = time;
    } else if (repair || everyMin !== base.every_min) out.every_min = everyMin;
    const extra = Object.fromEntries(job.fields.filter(changedField).map((f) => [f.key, fieldHours(f)]));
    if (Object.keys(extra).length) out.extra = extra;
    return out;
  };

  const submit = () =>
    save.mutate(
      { id: job.id, body: body() },
      {
        onSuccess: () => {
          toast.success(t("schedules.saved"));
          onClose();
        },
        onError: (e) => toast.error(errText(e, t("schedules.saveFailed"))),
      },
    );

  return (
    <FormDialog open onOpenChange={(o) => !o && onClose()} dirty={dirty} busy={save.isPending} className="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>{t(`schedules.jobs.${job.id}.name`)}</DialogTitle>
        <DialogDescription>{t(`schedules.jobs.${job.id}.desc`)}</DialogDescription>
      </DialogHeader>
      <div className="space-y-4">
        {job.error ? (
          <p role="alert" className="text-sm text-destructive">
            {t("schedules.invalidNote", { why: job.error })}
          </p>
        ) : null}
        <SwitchRow
          id="job-enabled"
          label={t("schedules.enabled")}
          description={job.always_on ? t(`schedules.jobs.${job.id}.alwaysOn`) : undefined}
          checked={enabled}
          disabled={job.always_on}
          onCheckedChange={setEnabled}
        />
        {job.kind === "daily" ? (
          <>
            <div className="flex flex-col gap-1.5">
              <Label>{t("schedules.days")}</Label>
              <div className="flex flex-wrap gap-1.5" role="group" aria-label={t("schedules.days")}>
                {Array.from({ length: 7 }, (_, d) => {
                  const on = days.includes(d);
                  return (
                    <Button
                      key={d}
                      type="button"
                      size="sm"
                      variant={on ? "default" : "outline"}
                      aria-pressed={on}
                      className={cn("w-11 px-0")}
                      onClick={() => setDays(on ? days.filter((x) => x !== d) : [...days, d].sort())}
                    >
                      {weekdayName(d)}
                    </Button>
                  );
                })}
              </div>
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="job-time">{t("schedules.time")}</Label>
              <Input id="job-time" type="time" value={time} onChange={(e) => setTime(e.target.value)} className="w-32" />
            </div>
          </>
        ) : (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="job-every">{t("schedules.everyLabel")}</Label>
            <div className="flex gap-2">
              <Input id="job-every" type="number" min={1} value={everyN} onChange={(e) => setEveryN(e.target.value)} className="w-24" />
              <Select value={everyUnit} onValueChange={(v) => setEveryUnit(v as EveryUnit)}>
                <SelectTrigger className="w-32" aria-label={t("schedules.unit")}>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(["minutes", "hours", "days"] as const).map((u) => (
                    <SelectItem key={u} value={u}>
                      {t(`schedules.units.${u}`)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
        )}
        {job.fields.map((f) => (
          <div key={f.key} className="flex flex-col gap-1.5">
            <Label htmlFor={`job-f-${f.key}`}>{t(`schedules.jobs.${job.id}.field.${f.key}`)}</Label>
            <div className="flex gap-2">
              <Input
                id={`job-f-${f.key}`}
                type="number"
                value={vals[f.key].n}
                onChange={(e) => setVals({ ...vals, [f.key]: { ...vals[f.key], n: e.target.value } })}
                className="w-24"
              />
              {f.unit === "hours" ? (
                <Select
                  value={vals[f.key].unit}
                  onValueChange={(u) => {
                    const cur = vals[f.key];
                    const hrs = fieldHours(f);
                    const n = Number.isFinite(hrs) ? String(toUnit(hrs, u as Unit)) : cur.n;
                    setVals({ ...vals, [f.key]: { n, unit: u as Unit } });
                  }}
                >
                  <SelectTrigger className="w-32" aria-label={t("schedules.unit")}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="hours">{t("schedules.units.hours")}</SelectItem>
                    <SelectItem value="days">{t("schedules.units.days")}</SelectItem>
                  </SelectContent>
                </Select>
              ) : (
                <span className="self-center text-sm text-muted-foreground">{t(`schedules.units.${f.unit}`)}</span>
              )}
            </div>
            <p className="text-xs text-muted-foreground">
              {rangeText(t, f)}
              {` ${t(`schedules.jobs.${job.id}.fieldHint.${f.key}`)}`}
            </p>
          </div>
        ))}
        <p className="text-xs text-muted-foreground" data-testid="job-last">
          {job.last_run_at
            ? t("schedules.lastRun", { when: formatDateTime(job.last_run_at, { timeZone: zone, zoneName: true }) }) + (job.last_result ? ` · ${job.last_result}` : "")
            : t("schedules.neverRun")}
        </p>
      </div>
      <DialogFooter>
        <Button
          type="button"
          variant="outline"
          className="sm:mr-auto"
          disabled={run.isPending || job.running}
          onClick={() =>
            run.mutate(job, {
              onSuccess: () => toast.success(t("schedules.runQueued")),
              onError: (e) => toast.error(errText(e, t("schedules.runFailed"))),
            })
          }
        >
          {job.running ? t("schedules.running") : t("schedules.runNow")}
        </Button>
        <Button type="button" variant="ghost" onClick={onClose}>
          {t("common.cancel")}
        </Button>
        <Button type="button" disabled={!valid || !dirty || save.isPending} onClick={submit}>
          {t("archiveX.save")}
        </Button>
      </DialogFooter>
    </FormDialog>
  );
}
