import type { OverflowGroup } from "@/components/ui/overflow-menu";

/** Groups with hidden items and empty groups dropped. */
export function visibleGroups(groups: OverflowGroup[]): OverflowGroup[] {
  return groups.map((g) => ({ ...g, items: g.items.filter((i) => !i.hidden) })).filter((g) => g.items.length > 0);
}
