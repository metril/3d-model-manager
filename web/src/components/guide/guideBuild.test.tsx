import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { GuideBuild } from "@/api/types";
import { BuildCostBlock } from "@/components/guide/BuildCostBlock";
import "@/i18n";

const build = (cost: Partial<GuideBuild["cost"]>): GuideBuild => ({
  id: null,
  copies: 1,
  started_at: null,
  reading: false,
  last_finished: null,
  parts: [{ id: "a", needed: 1, done: 0, printing: 0, queued: 0, missing: 1, ticked: false, print: null }],
  items: [],
  cost: { print: 0, bought: 0, total: 0, complete: true, currency: "EUR", unpriced: [], ...cost },
});

describe("BuildCostBlock", () => {
  it("never shows an unknown cost as zero", () => {
    const onShow = vi.fn();
    const unpriced = [{ kind: "part" as const, id: "a", name: "Arm", reason: "not_sliced" as const }];
    render(<BuildCostBlock build={build({ complete: false, unpriced })} onShow={onShow} />);
    expect(screen.queryByText(/0[.,]00/)).toBeNull();
    expect(screen.getByText("Total without 1 unpriced")).toBeTruthy();
    screen.getByRole("button", { name: "Arm" }).click();
    expect(onShow).toHaveBeenCalledWith("part", "a");
  });

  it("shows a price of zero as one", () => {
    render(<BuildCostBlock build={build({})} onShow={vi.fn()} />);
    expect(screen.getAllByText(/0[.,]00/).length).toBe(2);
  });
});
