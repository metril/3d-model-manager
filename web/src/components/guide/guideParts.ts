/** Which 3D components a guide part is, and which steps use it. */
import { withMaker } from "@/lib/hardware";
import { drawnHardware } from "@/components/viewer/guide/hardware";
import type { GuideOutline, GuidePart, GuideStep, GuideStepSummary } from "@/api/types";

interface Component {
  id: string;
  ref: { path: string; part: string | null };
}

export function partComponents(part: GuidePart, components: Component[]): string[] {
  return components
    .filter((c) => c.ref.path === part.ref.path && c.ref.part === (part.ref.part ?? null))
    .map((c) => c.id);
}

/** A step uses a part it lists, or whose component one of its actions names. */
export function stepsUsing(guide: Pick<GuideOutline, "sections">, part: GuidePart, components: Component[]): GuideStepSummary[] {
  const ids = partComponents(part, components);
  return guide.sections
    .flatMap((s) => s.steps)
    .filter((step) => step.parts.some((p) => p.part === part.id) || ids.some((id) => Object.hasOwn(step.components, id)));
}

/** What a step's "For this step" table lists. */
export function stepNeeds(guide: Pick<GuideOutline, "parts" | "items">, step: Pick<GuideStep, "parts" | "hardware">) {
  return [
    ...step.parts.map((p) => ({
      key: `p:${p.part}`,
      item: undefined as string | undefined,
      name: guide.parts.find((x) => x.id === p.part)?.name ?? p.part,
      quantity: String(p.quantity),
      where: null as string | null | undefined,
    })),
    ...step.hardware.map((h) => {
      const item = guide.items.find((x) => x.id === h.item);
      return {
        key: `h:${h.item}:${h.where ?? ""}`,
        item: h.item as string | undefined,
        name: item ? withMaker(item.name ?? h.item, item.source) : h.item,
        quantity: `${h.quantity}${item?.unit ? ` ${item.unit}` : ""}`,
        where: h.where,
      };
    }),
  ];
}

/** The bought items the guide can show in 3D: placed somewhere, with a form. */
export function shownItems(
  guide: Pick<GuideOutline, "items"> & Partial<Pick<GuideOutline, "sections">>,
  step?: Pick<GuideStep, "actions">,
): Set<string> {
  const placed = new Set([
    ...(guide.sections?.flatMap((s) => s.steps.flatMap((x) => x.placed?.map((p) => p.item) ?? [])) ?? []),
    ...(step?.actions.flatMap((a) => a.places?.map((p) => p.item) ?? []) ?? []),
  ]);
  return new Set(guide.items.filter((i) => placed.has(i.id) && drawnHardware(i)).map((i) => i.id));
}

/** Scrolls a row into its own panel. The page (`main`, or the document) is
 * never scrolled: in the stacked layout there is no other scroller. */
export function showInScroller(row: HTMLElement) {
  const { body, defaultView } = row.ownerDocument;
  for (let box = row.parentElement; box && box !== body && box.tagName !== "MAIN"; box = box.parentElement) {
    if (box.scrollHeight <= box.clientHeight || !/auto|scroll/.test(defaultView!.getComputedStyle(box).overflowY)) continue;
    const at = row.getBoundingClientRect();
    const view = box.getBoundingClientRect();
    if (at.top < view.top) box.scrollTop -= view.top - at.top;
    else if (at.bottom > view.bottom) box.scrollTop += Math.min(at.bottom - view.bottom, at.top - view.top);
    return;
  }
}
