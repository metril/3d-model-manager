/** A bought item for a catalogue entry: the guide's own if it has one. */
import type { GuideStep, HardwareOut } from "@/api/types";
import { newId, updateStep, upsert, type Draft, type DraftItem } from "./draft";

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

/** Puts one of an item into a step, adding the item to the list if new. */
export function itemIntoStep(draft: Draft, step: GuideStep, item: DraftItem): Draft {
  const listed = draft.items.some((i) => i.id === item.id) ? draft : upsert(draft, "items", item);
  return updateStep(listed, step, (s) => ({ ...s, hardware: [...s.hardware, { item: item.id, quantity: 1 }] }));
}

/** Trimmed, `null` when empty: what an optional field stores. */
export const orNull = (value: string | undefined) => value?.trim() || null;
