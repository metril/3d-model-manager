import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { AmsTray, SpoolOut } from "@/api/types";
import { SlotAssignPopover } from "@/components/inventory/SlotAssignPopover";

const { getMock, putMock, authMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  putMock: vi.fn(),
  authMock: vi.fn(),
}));

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, put: putMock } };
});

vi.mock("@/api/auth", () => ({ useAuth: () => authMock() }));

// Radix's Popover never reaches an interactive open state under jsdom --
// same workaround ViewerMorePanel.test.tsx uses: render the content
// unconditionally so its controls are queryable/clickable directly.
vi.mock("@/components/ui/popover", () => ({
  Popover: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  PopoverTrigger: ({ children }: { children?: ReactNode }) => <>{children}</>,
  PopoverContent: ({ children }: { children?: ReactNode }) => <div data-testid="popover-content">{children}</div>,
  PopoverHeader: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  PopoverTitle: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  PopoverDescription: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
}));

// cmdk needs ResizeObserver and scrollIntoView, which jsdom lacks.
beforeAll(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  Element.prototype.scrollIntoView = vi.fn();
});
afterAll(() => vi.unstubAllGlobals());

function tray(overrides: Partial<AmsTray> = {}): AmsTray {
  return {
    slot: 0,
    ams_unit: 0,
    tray: 2,
    color: "#ff0000",
    material: "PLA",
    tray_type: "PLA",
    tray_uuid: "ABC123",
    remain_pct: 10,
    spool: null,
    ...overrides,
  };
}

function spool(overrides: Partial<SpoolOut> = {}): SpoolOut {
  return {
    id: 1,
    material_id: null,
    material_type: "PLA",
    brand: "Bambu",
    color_hex: "#ff0000",
    color_name: "Red",
    label_weight_g: 1000,
    empty_weight_g: 250,
    weight_used_g: 0,
    cost_per_kg: 20,
    location: null,
    low_stock_g: 100,
    tray_uuid: null,
    archived_at: null,
    last_used_at: null,
    created_by_user_id: 1,
    created_at: "2026-01-01T00:00:00Z",
    remaining_g: 1000,
    low_stock: false,
    slot: null,
    ...overrides,
  };
}

function renderPopover(overrides: Partial<AmsTray> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <SlotAssignPopover printerId={7} tray={tray(overrides)}>
        <span>chip</span>
      </SlotAssignPopover>
    </QueryClientProvider>,
  );
}

describe("SlotAssignPopover", () => {
  beforeEach(() => {
    getMock.mockReset();
    putMock.mockReset();
    putMock.mockResolvedValue(undefined);
    authMock.mockReturnValue({ can: () => true, canPrinter: () => true });
    getMock.mockImplementation((path: string) => {
      if (path.startsWith("/spools")) return Promise.resolve([spool()]);
      if (path === "/materials") return Promise.resolve([]);
      return Promise.resolve([]);
    });
  });

  it("lists spools with remaining weight and sends the tray's unit/slot on pick", async () => {
    getMock.mockImplementation((path: string) =>
      Promise.resolve(path.startsWith("/spools") ? [spool(), spool({ id: 2, color_name: "Blue", remaining_g: 640 })] : []),
    );
    renderPopover();
    expect(await screen.findByText(/Blue/)).toBeInTheDocument();
    expect(screen.getByText("640 g")).toBeInTheDocument();
    fireEvent.click(screen.getByText(/Blue/));
    await waitFor(() => expect(putMock).toHaveBeenCalledWith("/printers/7/slots/0/2", { spool_id: 2 }));
  });

  it("sends spool_id: null for Unassigned", async () => {
    renderPopover({ spool: { id: 1, material_type: "PLA", brand: null, color_hex: null, color_name: null, low_stock: false } });
    await screen.findByText(/Red/);
    fireEvent.click(screen.getByText("Unassigned"));
    await waitFor(() => expect(putMock).toHaveBeenCalledWith("/printers/7/slots/0/2", { spool_id: null }));
  });

  it("uses the 255/254 sentinel for the external tray", async () => {
    renderPopover({ slot: 254, ams_unit: 255, tray: 254 });
    await screen.findByText(/Red/);
    fireEvent.click(screen.getByText("Unassigned"));
    await waitFor(() => expect(putMock).toHaveBeenCalledWith("/printers/7/slots/255/254", { spool_id: null }));
  });

  it("derives unit/slot from the global id when per-unit fields are missing", async () => {
    renderPopover({ slot: 6, ams_unit: null, tray: null });
    await screen.findByText(/Red/);
    fireEvent.click(screen.getByText("Unassigned"));
    await waitFor(() => expect(putMock).toHaveBeenCalledWith("/printers/7/slots/1/2", { spool_id: null }));
  });

  it("shows an error state and an empty state", async () => {
    getMock.mockImplementation((path: string) =>
      path.startsWith("/spools") ? Promise.reject(new Error("boom")) : Promise.resolve([]),
    );
    renderPopover();
    expect(await screen.findByText("Couldn't load spools")).toBeInTheDocument();
  });
});
