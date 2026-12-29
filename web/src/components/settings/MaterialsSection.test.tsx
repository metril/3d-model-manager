import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";

import { MaterialsSection } from "@/components/settings/MaterialsSection";
import type { MaterialOut } from "@/api/types";

// Same hoisted-mock pattern as CategoriesSection.test.tsx / PrintsTab.test.tsx.
const { getMock, postMock, patchMock, deleteMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  patchMock: vi.fn(),
  deleteMock: vi.fn(),
}));

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return {
    ...actual,
    api: { ...actual.api, get: getMock, post: postMock, patch: patchMock, delete: deleteMock },
  };
});

// Radix's Select never reaches an interactive open state under jsdom -- swap
// it for a plain native <select>, same workaround as PrintsTab.test.tsx.
vi.mock("@/components/ui/select", () => ({
  Select: ({
    value,
    onValueChange,
    children,
    ...rest
  }: {
    value?: string;
    onValueChange: (value: string) => void;
    children?: ReactNode;
  } & Record<string, unknown>) => (
    <select value={value} onChange={(event) => onValueChange(event.target.value)} {...rest}>
      {children}
    </select>
  ),
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: ({ children }: { children?: ReactNode }) => <>{children}</>,
  SelectItem: ({ value, children }: { value: string; children?: ReactNode }) => (
    <option value={value}>{children}</option>
  ),
}));

vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => true }) }));

function material(overrides: Partial<MaterialOut> = {}): MaterialOut {
  return {
    id: 1,
    name: "Galaxy Black",
    kind: "PLA",
    color: "#111111",
    vendor: "Bambu",
    notes: null,
    print_count: 2,
    can_edit: true,
    ...overrides,
  };
}

function setupGet(materials: MaterialOut[] = []) {
  getMock.mockImplementation((path: string) => {
    if (path === "/materials") return Promise.resolve(materials);
    return Promise.resolve([]);
  });
}

function renderSection() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MaterialsSection />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  getMock.mockReset();
  setupGet();
  postMock.mockReset().mockResolvedValue(material());
  patchMock.mockReset().mockResolvedValue(material());
  deleteMock.mockReset().mockResolvedValue(undefined);
});

describe("MaterialsSection -- list", () => {
  it("shows a loading skeleton then the empty state when there are no materials", async () => {
    setupGet([]);
    renderSection();

    expect(await screen.findByText("No materials yet.")).toBeInTheDocument();
  });

  it("renders materials with kind, vendor, and print count", async () => {
    setupGet([material()]);
    renderSection();

    const row = within((await screen.findByText("Galaxy Black")).closest("tr")!);
    expect(row.getByText("PLA")).toBeInTheDocument();
    expect(row.getByText("Bambu")).toBeInTheDocument();
    expect(row.getByText("2")).toBeInTheDocument();
  });

  it("offers kinds it does not know after the known ones, with counts that add up", async () => {
    setupGet([
      material(),
      material({ id: 2, name: "Carbon", kind: "PA-CF" as MaterialOut["kind"] }),
      material({ id: 3, name: "Blank", kind: "" as MaterialOut["kind"] }),
      material({ id: 4, name: "Unset", kind: null as unknown as MaterialOut["kind"] }),
    ]);
    renderSection();
    await screen.findByText("Galaxy Black");
    const kind = screen.getByRole("combobox", { name: "Kind" });
    expect(within(kind).getAllByRole("option").map((o) => o.textContent)).toEqual(["Any kind (4)", "PLA (1)", "Other (2)", "PA-CF (1)"]);
    fireEvent.change(kind, { target: { value: "PA-CF" } });
    expect(screen.getByRole("status")).toHaveTextContent("1 material");
  });

  it("narrows by search, kind and vendor", async () => {
    setupGet([material(), material({ id: 2, name: "Clear", kind: "PETG", vendor: "Sunlu" })]);
    renderSection();
    await screen.findByText("Galaxy Black");
    const shown = () => ["Galaxy Black", "Clear"].filter((n) => screen.queryByRole("cell", { name: new RegExp(`^${n}`) }));
    const search = screen.getByRole("textbox", { name: "Search" });

    fireEvent.change(search, { target: { value: "sunlu" } });
    expect(shown()).toEqual(["Clear"]);
    expect(screen.getByRole("status")).toHaveTextContent("1 material");
    fireEvent.change(search, { target: { value: "" } });

    fireEvent.change(screen.getByRole("combobox", { name: "Kind" }), { target: { value: "PLA" } });
    expect(shown()).toEqual(["Galaxy Black"]);
    fireEvent.change(screen.getByRole("combobox", { name: "Vendor" }), { target: { value: "Sunlu" } });
    expect(shown()).toEqual([]);
    expect(screen.getByText("No materials match these filters.")).toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "Kind" }), { target: { value: "" } });
    expect(shown()).toEqual(["Clear"]);
  });
});

describe("MaterialsSection -- add", () => {
  it("submits the add-material dialog with the entered fields", async () => {
    setupGet([]);
    renderSection();

    fireEvent.click(await screen.findByRole("button", { name: "Add material" }));
    const dialog = screen.getByRole("complementary");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Clear PETG" } });
    fireEvent.change(within(dialog).getByLabelText("Kind"), { target: { value: "PETG" } });
    fireEvent.click(screen.getByLabelText("Color"));
    fireEvent.change(screen.getByLabelText("Hex color"), { target: { value: "#ffffff" } });
    fireEvent.keyDown(screen.getByLabelText("Hex color"), { key: "Escape" });
    fireEvent.change(within(dialog).getByLabelText("Vendor"), { target: { value: "Polymaker" } });

    fireEvent.click(within(dialog).getByRole("button", { name: "Add material" }));

    await waitFor(() =>
      expect(postMock).toHaveBeenCalledExactlyOnceWith("/materials", {
        name: "Clear PETG",
        kind: "PETG",
        color: "#ffffff",
        vendor: "Polymaker",
        notes: null,
      }),
    );
  });
});

describe("MaterialsSection -- edit", () => {
  it("prefills the edit dialog and calls update with changes", async () => {
    setupGet([material()]);
    renderSection();

    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const dialog = screen.getByRole("complementary");
    expect(screen.getByLabelText("Name")).toHaveValue("Galaxy Black");
    expect(within(dialog).getByLabelText("Kind")).toHaveValue("PLA");

    fireEvent.change(within(dialog).getByLabelText("Vendor"), { target: { value: "Overture" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));

    await waitFor(() =>
      expect(patchMock).toHaveBeenCalledExactlyOnceWith("/materials/1", {
        name: "Galaxy Black",
        kind: "PLA",
        color: "#111111",
        vendor: "Overture",
        notes: null,
      }),
    );
  });
});

describe("MaterialsSection -- error state", () => {
  it("shows a styled error card with Retry when the list query fails, and refetches on click", async () => {
    getMock.mockReset();
    getMock.mockImplementation((path: string) => {
      if (path === "/materials") return Promise.reject(new Error("boom"));
      return Promise.resolve([]);
    });
    renderSection();

    expect(await screen.findByText("Couldn't load materials")).toBeInTheDocument();
    expect(screen.queryByText("not found")).not.toBeInTheDocument();

    getMock.mockImplementation((path: string) => {
      if (path === "/materials") return Promise.resolve([material()]);
      return Promise.resolve([]);
    });
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("Galaxy Black")).toBeInTheDocument();
  });
});

describe("MaterialsSection -- delete", () => {
  it("hides the row with an Undo window and deletes only after it expires", async () => {
    setupGet([material({ print_count: 3 })]);
    renderSection();

    const del = await screen.findByRole("button", { name: "Delete" });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      fireEvent.click(del);
      expect(screen.queryByText("Galaxy Black")).toBeNull();
      expect(deleteMock).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(6600);
      expect(deleteMock).toHaveBeenCalledExactlyOnceWith("/materials/1");
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows the no-prints note in the edit pane when print_count is 0", async () => {
    setupGet([material({ print_count: 0 })]);
    renderSection();

    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const pane = screen.getByRole("complementary");
    expect(within(pane).getByText("This material has no prints logged against it.")).toBeInTheDocument();
  });

});
