import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { GuideOutline, ModelDetail } from "@/api/types";
import { PartsList } from "@/components/guide/PartsList";
import "@/i18n";

vi.mock("@/api/guideBuild", () => ({
  useGuideBuild: () => ({
    data: {
      copies: 3,
      parts: [{ id: "a", needed: 12, done: 2, printing: 1, queued: 0, missing: 9 }],
      items: [{ id: "n", needed: 60, cost: null }],
    },
  }),
}));
vi.mock("@/api/guides", () => ({
  useGuideProgress: () => ({ data: undefined }),
  useGuideTick: () => ({ mutate: vi.fn() }),
}));
vi.mock("@/components/model-detail/dock/viewerState", () => {
  const playback = { subscribe: () => () => {}, getSnapshot: () => NONE, select: () => {} };
  const NONE = { selected: [] };
  const components: never[] = [];
  return { useGuideState: () => ({ components, playback }) };
});
vi.mock("@/components/guide/BuildBar", () => ({ BuildBar: () => null }));
vi.mock("@/components/guide/BuildCostBlock", () => ({ BuildCostBlock: () => null }));

const guide = {
  revision_id: 1,
  parts: [{ id: "a", name: "Leg", quantity: 4, ref: { path: "leg.stl", part: null } }],
  items: [{ id: "n", name: "Screw", quantity: 20, unit: "pcs" }],
  tools: [],
  sections: [],
} as unknown as GuideOutline;

const show = () => render(<PartsList model={{ id: 1 } as ModelDetail} guide={guide} onStep={() => {}} />);

describe("PartsList with a build", () => {
  it("shows amounts for all copies, with the amount for one below", () => {
    show();
    expect(screen.getByRole("cell", { name: "12" })).toBeTruthy();
    expect(screen.getByRole("cell", { name: "60 pcs" })).toBeTruthy();
    expect(screen.getByText("4 per copy")).toBeTruthy();
    expect(screen.getByText("20 pcs per copy")).toBeTruthy();
  });

  it("accounts for every piece that is not done", () => {
    show();
    // Once in its column, once under the row; CSS shows one.
    expect(screen.getAllByText("1 printing, 9 missing")).toHaveLength(2);
  });
});
