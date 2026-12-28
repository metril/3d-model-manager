/** A kind as one text, `category` or `custom:` and a kind of one's own, as the address has it. */
import type { KindFilterValue } from "@/api/hardware";
import type { HardwareCategory } from "@/api/types";
import { CATEGORIES } from "@/lib/hardware";

export const kindKey = (v: { category: string; kind?: string | null }) => (v.kind ? `${v.category}:${v.kind}` : v.category);

export const readKind = (value: string | undefined): KindFilterValue | undefined => {
  if (!value) return undefined;
  const [category, ...rest] = value.split(":");
  if (!(CATEGORIES as readonly string[]).includes(category)) return undefined;
  return { category: category as HardwareCategory, kind: rest.length ? rest.join(":") : null };
};
