import type { GuideAction, GuideOut } from "@/api/types";

export const action = (id: string, over: Partial<GuideAction> = {}): GuideAction => ({
  id,
  text: id,
  adds: [],
  moves: [],
  ...over,
});

/** One section per list of steps' actions. */
export function guide(...steps: GuideAction[][]): GuideOut {
  return {
    version: 1,
    revision_id: 1,
    notes: [],
    parts: [],
    items: [],
    tools: [],
    warnings: [],
    can_edit: true,
    sections: [
      {
        id: "s",
        title: "S",
        steps: steps.map((actions, i) => ({
          id: `step${i}`,
          title: `Step ${i}`,
          warnings: [],
          photos: [],
          hardware: [],
          parts: [],
          actions,
        })),
      },
    ],
  };
}
