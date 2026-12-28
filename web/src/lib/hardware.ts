import type { TFunction } from "i18next";

import { ApiError } from "@/api/client";
import type { HardwareOut, HardwareSource } from "@/api/types";

export const failure = (error: unknown, fallback: string) =>
  error instanceof ApiError ? error.detail : error instanceof Error ? error.message : fallback;

/** How a maker is called; `null`: not known. */
export function makerName(t: TFunction, source: HardwareSource | null | undefined): string {
  if (!source) return t("hardwarePage.unknownMaker");
  return [source.brand, source.part_number].filter(Boolean).join(" ") || t("hardwarePage.unknownMaker");
}

/** The entry's name without its material and finish: the size. */
export function sizeName(hardware: HardwareOut): string {
  const extras = [hardware.spec.material, hardware.spec.finish].filter(Boolean).length;
  return extras ? hardware.name.split(", ").slice(0, -extras).join(", ") : hardware.name;
}

/** "ruthex, CNC Kitchen": the brands of an entry's makers. */
export const brands = (hardware: HardwareOut): string =>
  [...new Set(hardware.sources.map((s) => s.brand).filter(Boolean))].join(", ");

/** A guide or project line's name, with its maker where one is named. */
export const withMaker = (name: string, source: HardwareSource | null | undefined): string => {
  const maker = source ? [source.brand, source.part_number].filter(Boolean).join(" ") : "";
  return maker ? `${name} (${maker})` : name;
};
