import type { TFunction } from "i18next";

import type { ScheduleJob } from "@/api/types";
import { formatTimeOfDay } from "@/lib/format";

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

/** "12 hours to 90 days" for an hour field whose top end is whole days; else "1 to 3650 days". */
export function rangeText(t: TFunction, f: ScheduleJob["fields"][number]): string {
  if (f.unit === "hours" && f.max % 24 === 0) return t("schedules.rangeHours", {
      hours: t("schedules.hourCount", { count: f.min }),
      days: t("schedules.dayCount", { count: f.max / 24 }),
    });
  return t("schedules.range", { min: f.min, max: f.max, unit: t(`schedules.units.${f.unit}`) });
}

export function scheduleSummary(t: TFunction, j: ScheduleJob): string {
  if (j.kind === "interval") {
    const { n, unit } = splitEvery(j.every_min);
    return n === 1 ? t(`schedules.everyOne.${unit}`) : t(`schedules.every.${unit}`, { n });
  }
  const days = j.days.length === 7 ? t("schedules.daily") : j.days.map((d) => weekdayName(d)).join(", ");
  return `${days} · ${formatTimeOfDay(j.time)}`;
}
