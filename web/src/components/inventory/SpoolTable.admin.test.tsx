import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { SpoolOut } from "@/api/types";
import { SpoolTable } from "@/components/inventory/SpoolTable";

const { getMock, postMock, toastMock, authBox } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  toastMock: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
  authBox: { admin: false },
}));
vi.mock("sonner", () => ({ toast: toastMock }));

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, post: postMock } };
});
vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: (p: string) => p !== "admin" || authBox.admin, canPrinter: () => true }) }));
vi.mock("@/components/ui/select", () => import("@/test/selectMock"));

function spool(id: number, color: string): SpoolOut {
  return {
    id, material_id: null, material_type: "PLA", brand: "Bambu", color_hex: "#ff0000", color_name: color,
    label_weight_g: 1000, empty_weight_g: 250, weight_used_g: 100, cost_per_kg: 20, location: "Shelf A", location_id: 3,
    low_stock_g: 100, tray_uuid: null, archived_at: null, last_used_at: null, created_by_user_id: 1, can_edit: true,
    created_at: "2026-01-01T00:00:00Z", remaining_g: 900, low_stock: false, slot: null,
  };
}

function renderTable() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <SpoolTable onAdd={vi.fn()} onOpen={vi.fn()} />
    </QueryClientProvider>,
  );
}

describe("SpoolTable selection toolbar", () => {
  beforeEach(() => {
    getMock.mockReset();
    postMock.mockReset();
    toastMock.success.mockReset();
    getMock.mockImplementation((path: string) => {
      if (path.startsWith("/spools")) return Promise.resolve([spool(1, "Red"), spool(2, "Blue")]);
      if (path === "/storage-locations") return Promise.resolve([{ id: 3, name: "Shelf A", identifier: null, created_at: "" }]);
      return Promise.resolve([]);
    });
  });

  it("turns the count row into the selection bar, with equal buttons", async () => {
    renderTable();
    await screen.findByText("Red");
    expect(screen.getByRole("status")).toHaveTextContent("2 spools");
    expect(screen.queryByRole("button", { name: "Clear" })).toBeNull();
    fireEvent.click(screen.getByLabelText("Select PLA Red"));
    expect(screen.getByRole("status")).toHaveTextContent("1 selected");
    fireEvent.click(screen.getByRole("button", { name: "Select all" }));
    expect(screen.getByRole("status")).toHaveTextContent("2 selected");
    const clear = screen.getByRole("button", { name: "Clear" });
    expect(screen.getByRole("button", { name: "Select all" }).className).toBe(clear.className);
    expect(screen.getByRole("button", { name: "Delete" }).className).toContain("h-8 w-20 px-1 sm:w-26");
    fireEvent.click(clear);
    expect(screen.getByRole("status")).toHaveTextContent("2 spools");
  });

  it("filters by location here, leaving a hidden spool out of the selection until it is back", async () => {
    getMock.mockImplementation((path: string) => {
      if (path.startsWith("/spools")) return Promise.resolve([spool(1, "Red"), { ...spool(2, "Blue"), location_id: 5 }]);
      if (path === "/storage-locations") return Promise.resolve([{ id: 3, name: "Shelf A", identifier: null, created_at: "" }]);
      return Promise.resolve([]);
    });
    renderTable();
    await screen.findByText("Red");
    await screen.findByRole("option", { name: "Shelf A" });
    fireEvent.click(screen.getByRole("button", { name: "Select all" }));
    const location = screen.getByRole("combobox", { name: "Location" });
    fireEvent.change(location, { target: { value: "3" } });
    expect(screen.queryByText("Blue")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("1 selected");
    fireEvent.change(location, { target: { value: "" } });
    expect(screen.getByRole("status")).toHaveTextContent("2 selected");
  });

  it("bulk edit sends only the toggled fields", async () => {
    postMock.mockResolvedValue({ results: [{ id: 1, ok: true }], not_found: [] });
    renderTable();
    await screen.findByText("Red");
    fireEvent.click(screen.getByLabelText("Select PLA Red"));
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.change(await screen.findByLabelText("Cost / kg"), { target: { value: "25" } });
    fireEvent.click(screen.getByRole("button", { name: "Update 1 spool" }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/spools/bulk-update", { ids: [1], update: { cost_per_kg: 25 } }));
  });

  it("renders per-id errors from a partial bulk update", async () => {
    postMock.mockResolvedValue({ results: [{ id: 1, ok: false, error: "bad hex" }], not_found: [] });
    renderTable();
    await screen.findByText("Red");
    fireEvent.click(screen.getByLabelText("Select PLA Red"));
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.change(await screen.findByLabelText("Brand"), { target: { value: "X" } });
    fireEvent.click(screen.getByRole("button", { name: "Update 1 spool" }));
    expect(await screen.findByText("#1: bad hex")).toBeInTheDocument();
  });

  it("delete asks for confirmation with the count before posting", async () => {
    postMock.mockResolvedValue({ results: [{ id: 1, ok: true }, { id: 2, ok: true }], not_found: [] });
    renderTable();
    await screen.findByText("Red");
    fireEvent.click(screen.getByLabelText("Select all spools"));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("Delete 2 spools?")).toBeInTheDocument();
    expect(postMock).not.toHaveBeenCalled();
    const confirm = screen.getAllByRole("button", { name: "Delete" }).at(-1)!;
    fireEvent.click(confirm);
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/spools/bulk-delete", { ids: [1, 2] }));
    await waitFor(() => expect(toastMock.success).toHaveBeenCalledWith("Deleted 2 spools"));
  });

  it("archive posts bulk-archive for the selection", async () => {
    postMock.mockResolvedValue({ results: [{ id: 2, ok: true }], not_found: [] });
    renderTable();
    await screen.findByText("Red");
    fireEvent.click(screen.getByLabelText("Select PLA Blue"));
    fireEvent.click(screen.getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/spools/bulk-archive", { ids: [2] }));
    await waitFor(() => expect(toastMock.success).toHaveBeenCalledWith("Archived 1 spool"));
  });
});

describe("SpoolTable with other people's spools", () => {
  beforeEach(() => {
    getMock.mockReset();
    postMock.mockReset();
    toastMock.success.mockReset();
    getMock.mockImplementation((path: string) => {
      if (path.startsWith("/spools"))
        return Promise.resolve([spool(1, "Red"), spool(2, "Blue"), { ...spool(3, "Jade"), can_edit: false }]);
      if (path === "/admin/users") return Promise.resolve([{ id: 4, username: "cara", is_active: true }]);
      return Promise.resolve([]);
    });
  });
  const skippedRow = { id: 3, ok: false, code: "not_owner" };

  it("counts deleted spools from the result and reports the skipped one", async () => {
    postMock.mockResolvedValue({ results: [{ id: 1, ok: true }, skippedRow], not_found: [] });
    renderTable();
    await screen.findByText("Red");
    fireEvent.click(screen.getByLabelText("Select all spools"));
    const full = "1 that belongs to someone else will be skipped.";
    expect(screen.getByText("1 skipped")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByText(full)).toHaveClass("sr-only");
    // On a phone the sentence heads the "..." menu, as text rather than a choice.
    fireEvent.keyDown(screen.getByRole("button", { name: "More actions" }), { key: "Enter" });
    const menu = within(await screen.findByRole("menu"));
    expect(menu.getByText(full)).not.toHaveAttribute("role", "menuitem");
    fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("Delete 2 spools?")).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: "Delete" }).at(-1)!);
    await waitFor(() => expect(toastMock.success).toHaveBeenCalled());
    const message = String(toastMock.success.mock.calls[0][0]);
    expect(message).toContain("1 spool");
    expect(message).toContain("Skipped 1 that belongs to someone else.");
  });

  it("offers no edit or delete when everything selected is someone else's", async () => {
    renderTable();
    await screen.findByText("Red");
    fireEvent.click(screen.getByLabelText("Select PLA Jade"));
    for (const name of ["Edit", "Archive", "Delete"]) expect(screen.queryByRole("button", { name })).toBeNull();
  });

  it("lets an admin change the owner", async () => {
    authBox.admin = true;
    postMock.mockResolvedValue({ type: "spools", count: 1, dry_run: false });
    renderTable();
    await screen.findByText("Red");
    fireEvent.click(screen.getByLabelText("Select PLA Red"));
    fireEvent.click(screen.getByRole("button", { name: "Change owner" }));
    await screen.findByRole("option", { name: "cara" });
    fireEvent.change(screen.getByLabelText("New owner"), { target: { value: "4" } });
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Change owner" }));
    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith("/admin/ownership/assign", { type: "spools", ids: [1], to_user: 4 }),
    );
    authBox.admin = false;
  });
});
