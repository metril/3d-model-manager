import type { TFunction } from "i18next";

import type { ScheduleJob } from "@/api/types";

/** Short weekday names (0 = Monday), in the viewer's locale. */
export const weekdayName = (d: number, style: "short" | "narrow" = "short") =>
  new Date(2024, 0, 1 + d).toLocaleDateString(undefined, { weekday: style });

export type EveryUnit = "minutes" | "hours" | "days";
const MIN: Record<EveryUnit, number> = { minutes: 1, hours: 60, days: 1440 };

/** Largest unit that divides the interval evenly. */
export function splitEvery(min: number): { n: number; unit: EveryUnit } {
  if (min % 1440 === 0) return { n: min / 1440, unit: "days" };
  if (min % 60 === 0) return { n: min / 60, unit: "hours" };
  return { n: min, unit: "minutes" };
}
export const joinEvery = (n: number, unit: EveryUnit) => n * MIN[unit];

export function scheduleSummary(t: TFunction, j: ScheduleJob): string {
  if (j.kind === "interval") {
    const { n, unit } = splitEvery(j.every_min);
    return t(`schedules.every.${unit}`, { n });
  }
  const all = j.days.length === 7;
  const days = all ? t("schedules.daily") : j.days.map((d) => weekdayName(d)).join(", ");
  return `${days} · ${j.time}`;
}

/** An instant shown in the app time zone, e.g. "Dec 13, 2026, 4:10 AM EST". */
export function formatInZone(iso: string | null | undefined, timeZone: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  try {
    return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short", timeZone }).format(d) + ` ${tzShort(d, timeZone)}`;
  } catch {
    return d.toISOString();
  }
}

function tzShort(d: Date, timeZone: string): string {
  const part = new Intl.DateTimeFormat("en-US", { timeZone, timeZoneName: "short" }).formatToParts(d).find((p) => p.type === "timeZoneName");
  return part?.value ?? timeZone;
}
