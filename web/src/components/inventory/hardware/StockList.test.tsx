import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { StockList } from "./StockList";

const { getMock, patchMock } = vi.hoisted(() => ({ getMock: vi.fn(), patchMock: vi.fn() }));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, patch: patchMock } };
});
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => true, data: { id: 1 } }) }));

const source = (id: number, brand: string) => ({ id, brand, part_number: null });
const part = (id: number, brand: string | null, quantity: number) => ({
  id,
  source: brand ? source(id, brand) : null,
  quantity,
  unit_cost: null,
  location: null,
  notes: null,
  updated_at: "2026-12-28T00:00:00Z",
});
const row = (canEdit: boolean, owner = canEdit ? 1 : 2, everywhere = 140) => ({
  hardware: { id: 5, name: "Nut, hex, M3", spec: {}, sources: [] },
  base_key: "nut",
  owner: { id: owner, name: owner === 1 ? "me" : "Robin" },
  can_edit: canEdit,
  total: 140,
  total_everywhere: everywhere,
  size_total: 140,
  parts: [part(1, "ruthex", 100), part(2, null, 40)],
});

function show(canEdit: boolean, owner?: number, everywhere?: number) {
  getMock.mockImplementation((path: string) =>
    Promise.resolve(
      path.startsWith("/hardware-stock")
        ? { items: [row(canEdit, owner, everywhere)], next_cursor: null, total: 1 }
        : path.startsWith("/locations")
          ? [{ id: 3, name: "Drawer" }]
          : [],
    ),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <StockList all={!canEdit} />
    </QueryClientProvider>,
  );
}

describe("StockList", () => {
  beforeEach(() => {
    patchMock.mockReset().mockResolvedValue(row(true));
  });

  it("shows the total, what it is made of, and saves one maker's amount once", async () => {
    show(true);
    expect(await screen.findByText("ruthex 100 · Maker not known 40")).toBeInTheDocument();
    expect(screen.getByText("140")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Makers of Nut, hex, M3" }));
    const input = screen.getByRole("textbox", { name: "Amount of Nut, hex, M3, ruthex" });
    fireEvent.change(input, { target: { value: "90" } });
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.blur(input);
    await waitFor(() => expect(patchMock).toHaveBeenCalledWith("/hardware-stock/1", { quantity: 90 }));
    expect(patchMock).toHaveBeenCalledTimes(1);
  });

  it("has no fields on another person's stock", async () => {
    show(false);
    fireEvent.click(await screen.findByRole("button", { name: "Makers of Nut, hex, M3" }));
    expect(screen.queryByRole("textbox", { name: /Amount of/ })).not.toBeInTheDocument();
  });

  it("names whose stock an admin removes from", async () => {
    show(true, 2);
    fireEvent.click(await screen.findByRole("button", { name: /^Nut, hex, M3/ }));
    fireEvent.click(screen.getByRole("button", { name: "Remove ruthex" }));
    expect(await screen.findByText("100 leave Robin's stock.")).toBeInTheDocument();
  });

  it("says what is here and what there is in all places", async () => {
    show(true, 1, 185);
    fireEvent.click(await screen.findByRole("button", { name: /^Nut, hex, M3/ }));
    expect(screen.getByRole("dialog").textContent).toContain("140 here · 185 in total");
  });
});
