import { useMemo, useState } from "react";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { HardwarePage } from "./HardwarePage";
import "@/i18n";

const route = vi.hoisted(() => ({ tab: undefined as string | undefined }));
vi.mock("@tanstack/react-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tanstack/react-router")>()),
  useNavigate: () => () => {},
  // As the real one: built of hooks, so it must be called the same times each render.
  getRouteApi: () => ({
    useSearch: () => {
      useMemo(() => 0, []);
      return useState(0) && route;
    },
  }),
}));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => false }) }));
vi.mock("@/components/inventory/hardware/StockList", () => ({ StockList: ({ all }: { all: boolean }) => <p>{all ? "everyone" : "mine"}</p> }));
vi.mock("@/components/inventory/hardware/CatalogueList", () => ({ CatalogueList: () => <p>catalogue</p> }));
vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });

describe("HardwarePage", () => {
  it("changes between its tabs", () => {
    route.tab = undefined;
    const view = render(<HardwarePage key="same" />);
    for (const [tab, shown] of [["all", "everyone"], ["catalogue", "catalogue"], [undefined, "mine"]] as const) {
      route.tab = tab;
      view.rerender(<HardwarePage key="same" />);
      view.rerender(<HardwarePage key="same" />);
      expect(screen.getByText(shown)).toBeTruthy();
    }
  });
});
