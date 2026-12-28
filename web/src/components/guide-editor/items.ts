/** A bought item for a catalogue entry: the guide's own if it has one. */
import type { HardwareOut } from "@/api/types";
import { newId, upsert, type Draft, type DraftItem } from "./draft";

export function itemFor(draft: Draft, hardware: HardwareOut): DraftItem {
  return (
    draft.items.find((i) => i.hardware_id === hardware.id) ?? {
      id: newId(draft, "item"),
      hardware_id: hardware.id,
      name: null,
      quantity: 1,
      hardware,
    }
  );
}

/** Puts `quantity` of an item into a step, adding the item to the list if new. */
export function itemIntoStep(draft: Draft, stepId: string, item: DraftItem): Draft {
  const listed = draft.items.some((i) => i.id === item.id) ? draft : upsert(draft, "items", item);
  return {
    ...listed,
    sections: listed.sections.map((section) => ({
      ...section,
      steps: section.steps.map((step) =>
        step.id === stepId ? { ...step, hardware: [...step.hardware, { item: item.id, quantity: 1 }] } : step,
      ),
    })),
  };
}

/** Trimmed, `null` when empty: what an optional field stores. */
export const orNull = (value: string | undefined) => value?.trim() || null;
