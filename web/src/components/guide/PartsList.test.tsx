import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { GuideOutline, ModelDetail } from "@/api/types";
import { PartsCsvButton } from "@/components/guide/PartsCsvButton";
import { PartsList } from "@/components/guide/PartsList";
import "@/i18n";

vi.mock("@/api/guideBuild", () => ({
  useGuideBuild: () => ({
    data: {
      copies: 3,
      parts: [{ id: "a", needed: 12, done: 2, printing: 1, queued: 0, missing: 9 }],
      items: [
        { id: "n", needed: 60, cost: null, have_total: 40, have: [{ source: null, material: null, quantity: 40 }], unknown_maker: 0, to_buy: 20 },
        { id: "w", needed: 3, cost: null, have_total: 9, have: [], unknown_maker: 0, to_buy: 0 },
      ],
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
  items: [
    { id: "n", name: "Screw", quantity: 20, unit: "pcs" },
    { id: "w", name: "Washer", quantity: 1 },
  ],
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

  it("shows the whole stock and what to buy, and only that on demand", () => {
    show();
    // In its column and, for narrow panels, under the row; CSS shows one.
    expect(screen.getByRole("button", { name: "40" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "40 in stock" })).toBeTruthy();
    expect(screen.getByText("Buy 20 pcs")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Shopping list" }).getAttribute("href")).toBe("/api/revisions/1/guide/build/to-buy.csv");
    fireEvent.click(screen.getByRole("switch", { name: "To buy only" }));
    expect(screen.queryByText("Washer")).toBeNull();
    expect(screen.getByText("Screw")).toBeTruthy();
  });

  it("right-aligns the number columns, headers too", () => {
    show();
    for (const name of ["In stock", "Done", "To buy"]) {
      expect(screen.getByRole("columnheader", { name }).className).toContain("text-right");
    }
    expect(screen.getByRole("button", { name: "40" }).closest("[role=cell]")!.className).toContain("text-right");
  });

  it("shows what to buy as a number, and none as a dash that reads as words", () => {
    show();
    expect(screen.getByRole("cell", { name: "20 pcs" })).toBeTruthy();
    expect(screen.getByRole("cell", { name: "Nothing to buy" }).querySelector("[aria-hidden]")!.textContent).toBe("–");
    expect(screen.queryByText("Buy 0")).toBeNull();
  });

  it("names both files by what they hold, at one width", () => {
    render(<PartsCsvButton revisionId={1} />);
    show();
    for (const name of ["Parts CSV", "Shopping list"]) {
      expect(screen.getByRole("link", { name }).className).toContain("w-[110px]");
    }
  });
});
