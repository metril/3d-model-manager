import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { PrintRecipe, SlicerProfile } from "@/api/types";
import { RecipeForm } from "@/components/inventory/RecipeForm";

const { getMock, patchMock } = vi.hoisted(() => ({ getMock: vi.fn(), patchMock: vi.fn() }));

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, patch: patchMock, put: patchMock, post: patchMock } };
});

vi.mock("@/components/ui/checkbox", () => ({
  Checkbox: ({
    checked,
    onCheckedChange,
    ...rest
  }: { checked?: boolean; onCheckedChange: (checked: boolean) => void } & Record<string, unknown>) => (
    <input type="checkbox" checked={checked} onChange={(e) => onCheckedChange(e.target.checked)} {...rest} />
  ),
}));

vi.mock("@/components/ui/select", () => ({
  Select: ({
    value,
    onValueChange,
    children,
    ...rest
  }: { value?: string; onValueChange: (value: string) => void; children?: ReactNode } & Record<string, unknown>) => (
    <select value={value} onChange={(e) => onValueChange(e.target.value)} {...rest}>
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

function profile(overrides: Partial<SlicerProfile>): SlicerProfile {
  return {
    id: 1,
    name: "x",
    kind: "process",
    printer_model: "A1 mini",
    nozzle_mm: 0.4,
    source: "import",
    printer_model_key: "a1mini",
    compat: [{ model_key: "a1mini", nozzle_mm: 0.4 }],
    created_by_user_id: 1,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    data: {},
    ...overrides,
  };
}

const PROFILES: SlicerProfile[] = [
  profile({ id: 1, kind: "printer", name: "A1 mini 0.4 printer", data: { curr_bed_type: ["Textured PEI Plate"] } }),
  profile({ id: 2, name: "Mini draft" }),
  profile({ id: 3, name: "P1S draft", printer_model: "P1S", printer_model_key: "p1s", compat: [{ model_key: "p1s", nozzle_mm: 0.4 }] }),
  profile({ id: 4, name: "Mini 0.6 strong", compat: [{ model_key: "a1mini", nozzle_mm: 0.6 }] }),
  profile({ id: 5, name: "Universal fast", printer_model: null, printer_model_key: null, compat: null }),
];

function recipe(overrides: Partial<PrintRecipe> = {}): PrintRecipe {
  return {
    id: 9,
    name: "R",
    printer_profile_id: 1,
    process_profile_id: 2,
    filament_profile_ids: [null, null, null, null],
    bed_type: "Textured PEI Plate",
    options: {},
    target_printer_id: null,
    target_printer_model: null,
    fanout: "single",
    n: null,
    created_by_user_id: 1,
    can_edit: true,
    created_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

function renderForm(r: PrintRecipe, onCopy?: () => void) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <RecipeForm open onOpenChange={() => {}} recipe={r} onCopy={onCopy} />
    </QueryClientProvider>,
  );
}

function processOptions(): string[] {
  const select = screen.getByLabelText("Process profile") as HTMLSelectElement;
  return Array.from(select.options).map((o) => o.text);
}

beforeEach(() => {
  getMock.mockReset();
  patchMock.mockReset().mockResolvedValue(recipe());
  getMock.mockImplementation((path: string) => {
    if (path.startsWith("/profiles?")) {
      const kind = new URL(path, "http://x").searchParams.get("kind");
      const items = PROFILES.filter((p) => p.kind === kind);
      return Promise.resolve({ items, total: items.length, nozzle_source: null });
    }
    return Promise.resolve([]);
  });
});

describe("RecipeForm scope filter", () => {
  it("lists only profiles matching the printer profile's model and nozzle, plus universal", async () => {
    renderForm(recipe());
    await screen.findByRole("option", { name: "Mini draft" });
    expect(processOptions()).toEqual(["Mini draft", "Universal fast"]);
  });

  it("'Show all profiles' reveals the rest, labelled with the reason", async () => {
    renderForm(recipe());
    await screen.findByRole("option", { name: "Mini draft" });
    fireEvent.click(screen.getByLabelText("Show all profiles"));
    expect(processOptions()).toEqual([
      "Mini draft",
      "Universal fast",
      "P1S draft (for P1S)",
      "Mini 0.6 strong (for 0.6 mm nozzle)",
    ]);
  });

  it("keeps an already-selected incompatible profile visible with a warning", async () => {
    renderForm(recipe({ process_profile_id: 3 }));
    await screen.findByRole("option", { name: "P1S draft (for P1S)" });
    expect(processOptions()).toEqual(["Mini draft", "Universal fast", "P1S draft (for P1S)"]);
    expect(screen.getByRole("status")).toHaveTextContent(/doesn't match/);
  });
});

describe("RecipeForm editor page", () => {
  it("lays out Recipe / Profiles / Filaments / Options cards under a header", async () => {
    renderForm(recipe({ name: "Draft run" }));
    await screen.findByRole("option", { name: "Mini draft" });
    const page = screen.getByRole("dialog", { name: "Draft run" });
    expect(within(page).getByRole("heading", { name: "Draft run" })).toBeInTheDocument();
    for (const title of ["Recipe", "Profiles", "Filaments (AMS slots)", "Options"]) {
      expect(within(page).getByRole("heading", { name: title })).toBeInTheDocument();
    }
  });

  it("marks a changed value with was + reset, and Discard asks before dropping edits", async () => {
    renderForm(recipe({ name: "Draft run" }));
    await screen.findByRole("option", { name: "Mini draft" });
    expect(screen.queryByText("Unsaved changes")).toBeNull();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Renamed" } });
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
    expect(screen.getByTestId("changed-dot")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Reset" }));
    expect(screen.getByLabelText("Name")).toHaveValue("Draft run");
    expect(screen.queryByText("Unsaved changes")).toBeNull();

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Renamed" } });
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(await screen.findByText("Discard changes?")).toBeInTheDocument();
  });
});

describe("RecipeForm arrange option", () => {
  const saved = async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(patchMock).toHaveBeenCalled());
    return (patchMock.mock.calls[0][1] as { options: Record<string, unknown> }).options;
  };

  it("defaults to Automatic and leaves arrange unset", async () => {
    renderForm(recipe({ options: { custom: 1 } }));
    await screen.findByRole("option", { name: "Mini draft" });
    expect(screen.getByLabelText("Arrange")).toHaveValue("auto");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "S" } });
    const options = await saved();
    expect(options).not.toHaveProperty("arrange");
    expect(options.custom).toBe(1);
  });

  it.each([["on", true], ["off", false]])("saves %s", async (choice, value) => {
    renderForm(recipe());
    await screen.findByRole("option", { name: "Mini draft" });
    fireEvent.change(screen.getByLabelText("Arrange"), { target: { value: choice } });
    expect(await saved()).toHaveProperty("arrange", value);
  });
});

describe("RecipeForm: someone else's recipe", () => {
  it("is read only and offers a copy", async () => {
    renderForm(recipe({ can_edit: false, created_by_username: "bob" }), () => {});
    expect(await screen.findByText(/Added by bob/)).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toBeDisabled();
    expect(screen.queryByRole("button", { name: /save/i })).toBeNull();
    expect(screen.getByRole("button", { name: "Make a copy" })).toBeInTheDocument();
  });
});
