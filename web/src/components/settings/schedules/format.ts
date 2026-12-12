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

export function scheduleSummary(t: TFunction, j: ScheduleJob): string {
  if (j.kind === "interval") {
    const { n, unit } = splitEvery(j.every_min);
    return n === 1 ? t(`schedules.everyOne.${unit}`) : t(`schedules.every.${unit}`, { n });
  }
  const days = j.days.length === 7 ? t("schedules.daily") : j.days.map((d) => weekdayName(d)).join(", ");
  return `${days} · ${formatTimeOfDay(j.time)}`;
}
