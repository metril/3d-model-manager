import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";

import type { EmbeddedSettings } from "@/api/slicing";
import type { PrintRecipe, SettingOverrides } from "@/api/types";
import { PrintSettingsPanel } from "@/components/print/PrintSettingsPanel";
import { cleanOverrides, printerBlock, sliceFields, type SettingsBase } from "@/components/print/printSettings";

const { postMock, getMock } = vi.hoisted(() => ({ postMock: vi.fn(), getMock: vi.fn() }));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, post: postMock, get: getMock } };
});
vi.mock("@tanstack/react-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tanstack/react-router")>()),
  Link: ({ to, search, children, className }: { to: string; search?: Record<string, unknown>; children?: ReactNode; className?: string }) => (
    <a href={`${to}?${new URLSearchParams(Object.entries(search ?? {}).map(([k, v]) => [k, String(v)]))}`} className={className}>
      {children}
    </a>
  ),
}));

let qc: QueryClient;
beforeEach(() => {
  postMock.mockReset();
  getMock.mockReset();
  getMock.mockImplementation((path: string) =>
    path === "/recipes/9/settings" ? Promise.resolve(RECIPE_SETTINGS) : new Promise(() => {}),
  );
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
});

function wrap(ui: ReactNode) {
  return <QueryClientProvider client={qc}>{ui}</QueryClientProvider>;
}

const EMBEDDED: EmbeddedSettings = {
  layer_height: 0.2,
  nozzle_mm: 0.4,
  print_settings_id: "0.20mm Standard @BBL A1M",
  printer_settings_id: "Bambu Lab A1 mini 0.4 nozzle",
  printer_model_key: "a1_mini",
  settings: {
    layer_height: 0.2,
    sparse_infill_density: "15%",
    sparse_infill_pattern: "gyroid",
    wall_loops: 2,
    top_shell_layers: 5,
    bottom_shell_layers: 3,
    enable_support: false,
    support_type: null,
    brim_type: "auto_brim",
  },
  filaments: [{ slot: 0, settings_id: "SUNLU PLA+ 2.0 @BBL A1M", type: "PLA", colour: "#f97316" }],
};
const RECIPE = {
  id: 9,
  name: "Generic PLA 0.2mm",
  process_profile_name: "0.28mm Extra Draft",
  process_layer_height_mm: 0.28,
  printer_profile_name: "Bambu Lab A1 mini 0.4 nozzle",
  filament_profile_ids: [4],
} as unknown as PrintRecipe;

const RECIPE_SETTINGS = {
  settings: {
    layer_height: 0.28,
    sparse_infill_density: "15%",
    sparse_infill_pattern: "cubic",
    wall_loops: 4,
    top_shell_layers: 5,
    bottom_shell_layers: 3,
    enable_support: true,
    support_type: "tree(auto)",
    brim_type: "auto_brim",
  },
  filaments: [{ slot: 0, settings_id: "Generic PLA", type: "PLA", colour: "#00AA00" }],
  printer_settings_id: "Bambu Lab A1 mini 0.4 nozzle",
  print_settings_id: "0.28mm Extra Draft",
};

function Harness({
  initial = "file",
  onChange,
  overrides: seed = {},
  gcode = false,
  fileId = 5,
}: {
  fileId?: number | null;
  initial?: SettingsBase;
  onChange?: (o: SettingOverrides) => void;
  overrides?: SettingOverrides;
  gcode?: boolean;
}) {
  const [base, setBase] = useState<SettingsBase>(initial);
  const [ov, setOv] = useState<SettingOverrides>(seed);
  const [recipeId, setRecipeId] = useState<number | null>(null);
  return wrap(
    <PrintSettingsPanel
      fileName="cover_L.3mf"
      fileId={fileId}
      printerId={2}
      base={base}
      available={{ file: !gcode, recipe: !gcode, sliced: gcode }}
      onBase={setBase}
      embedded={EMBEDDED}
      recipe={recipeId === 9 ? RECIPE : null}
      overrides={ov}
      onOverrides={(o) => {
        setOv(o);
        onChange?.(o);
      }}
      printerName="Printer A"
      filamentOptions={[{ profileId: 7, label: "Bambu PLA Basic", colour: "#e5e7eb", note: "AMS 1·2" }]}
      recipes={[
        { id: 9, label: "Generic PLA 0.2mm" },
        { id: 11, label: "Fine" },
        { id: 12, label: "Saved one" },
      ]}
      recipeId={recipeId}
      onRecipe={setRecipeId}
    />,
  );
}

describe("PrintSettingsPanel", () => {
  it("starts on the file's settings with File pills and the matching headline", () => {
    render(<Harness />);
    expect(screen.getByRole("radio", { name: "File settings" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText("Exactly what you saved in OrcaSlicer.")).toBeInTheDocument();
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("cover_L.3mf settings · no overrides");
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("Re-sliced with these values.");
    expect(screen.getByTestId("source-layer_height")).toHaveTextContent("File");
    expect(screen.getByTestId("setting-row-printer")).toHaveTextContent("Matches printer");
    expect(within(screen.getByTestId("setting-row-printer")).getByText("Locked")).toBeInTheDocument();
  });

  it("round-trips an override: amber badge, struck-through file value, Reset restores", () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    fireEvent.click(screen.getByRole("checkbox", { name: "Override Density" }));
    expect(onChange).toHaveBeenLastCalledWith({ sparse_infill_density: "15%" });
    fireEvent.change(screen.getByLabelText("Density"), { target: { value: "40" } });
    expect(onChange).toHaveBeenLastCalledWith({ sparse_infill_density: "40%" });
    const row = screen.getByTestId("setting-row-infill");
    expect(screen.getByTestId("source-infill")).toHaveTextContent("Override");
    expect(row.querySelector("s")).toHaveTextContent("15%");
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("cover_L.3mf settings · 1 override");
    fireEvent.click(within(row).getByRole("button", { name: "Reset Density" }));
    expect(onChange).toHaveBeenLastCalledWith({});
    expect(screen.getByTestId("source-infill")).toHaveTextContent("File");
  });

  it("overrides a filament slot with the first spool option and notes the re-slice", () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    fireEvent.click(screen.getByRole("checkbox", { name: "Override Filament" }));
    expect(onChange).toHaveBeenLastCalledWith({ filament_profile_ids: { "0": 7 } });
    const row = screen.getByTestId("setting-row-filament-0");
    expect(row).toHaveTextContent("re-slices");
    expect(row.querySelector("s")).toHaveTextContent("SUNLU PLA+ 2.0 @BBL A1M");
  });

  it("swaps the context row by mode inside one fixed-height slot", () => {
    render(<Harness />);
    const ctx = screen.getByTestId("settings-context");
    expect(ctx).toHaveClass("h-12");
    expect(within(ctx).getByText("Exactly what you saved in OrcaSlicer.")).toBeInTheDocument();
    expect(within(ctx).getByRole("button", { name: "Save as recipe" })).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Recipe" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: "Recipe" }));
    expect(within(ctx).getByRole("combobox", { name: "Recipe" })).toBeInTheDocument();
    expect(within(ctx).getByText("Edit recipe")).toHaveAttribute("aria-disabled", "true");
    expect(within(ctx).queryByRole("button", { name: "Save as recipe" })).not.toBeInTheDocument();
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("Recipe: none chosen");
  });

  it("shows recipe values against the file and keeps every row", async () => {
    const { unmount } = render(<Harness />);
    const fileRows = screen.getByTestId("settings-table").querySelectorAll("[data-slot=settings-row]").length;
    unmount();
    render(<Harness initial="recipe" />);
    fireEvent.change(screen.getByRole("combobox", { name: "Recipe" }), { target: { value: "9" } });
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("Recipe: Generic PLA 0.2mm");
    // Same-size skeletons while the recipe's values load.
    expect(screen.getByTestId("skeleton-wall_loops")).toBeInTheDocument();
    await screen.findByText("4");
    expect(screen.queryByTestId("skeleton-wall_loops")).not.toBeInTheDocument();
    expect(screen.queryByText("From the recipe")).not.toBeInTheDocument();
    // Differing: layer, walls, pattern, supports, filament name (+ process). Equal: shells, infill, brim.
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("6 settings differ from the file.");
    expect(screen.getByTestId("source-layer_height")).toHaveTextContent("Recipe");
    expect(screen.getByTestId("setting-row-layer_height").querySelector("s")).toHaveTextContent("0.2 mm");
    expect(screen.getByTestId("setting-row-wall_loops")).toHaveTextContent("4");
    expect(screen.getByTestId("setting-row-wall_loops").querySelector("s")).toHaveTextContent("2");
    expect(screen.getByTestId("setting-row-infill").querySelector("s")).toBeNull();
    expect(screen.getByTestId("setting-row-filament-0")).toHaveTextContent("Generic PLA");
    expect(screen.getByTestId("setting-row-filament-0").querySelector("span[style]")).toHaveStyle({ backgroundColor: "#00AA00" });
    expect(screen.getByTestId("settings-table").querySelectorAll("[data-slot=settings-row]")).toHaveLength(fileRows);
  });

  it("links Edit recipe to the recipe's edit form", () => {
    render(<Harness initial="recipe" />);
    fireEvent.change(screen.getByRole("combobox", { name: "Recipe" }), { target: { value: "11" } });
    const link = screen.getByRole("link", { name: "Edit recipe" });
    expect(link).toHaveAttribute("href", "/inventory/profiles?tab=recipes&edit=11&all=1");
  });

  it("saves the file's settings as a recipe, shows the hint and preselects it", async () => {
    postMock.mockResolvedValue({ id: 12, name: "cover_L · A1 mini 0.20mm" });
    render(<Harness overrides={{ sparse_infill_density: "40%" }} />);
    fireEvent.click(screen.getByRole("button", { name: "Save as recipe" }));
    const pop = await screen.findByTestId("save-recipe-popover");
    expect(within(pop).getByLabelText("Name")).toHaveValue("cover_L · A1 mini 0.20mm");
    expect(pop).toHaveTextContent("including 1 override");
    fireEvent.click(within(pop).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock).toHaveBeenCalledWith("/files/5/recipe-from-settings", {
      name: "cover_L · A1 mini 0.20mm",
      overrides: { sparse_infill_density: "40%" },
      printer_id: 2,
    });
    expect(await screen.findByText('Saved as recipe "cover_L · A1 mini 0.20mm".')).toBeInTheDocument();
    expect(screen.queryByTestId("save-recipe-popover")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: "Recipe" }));
    expect(screen.getByRole("combobox", { name: "Recipe" })).toHaveValue("12");
  });

  it("omits overrides when there are none and shows a taken name inline", async () => {
    postMock.mockImplementation(() => Promise.reject(new ApiError(409, "recipe_name_taken", "recipe_name_taken")));
    render(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: "Save as recipe" }));
    const pop = await screen.findByTestId("save-recipe-popover");
    expect(pop).not.toHaveTextContent("including");
    fireEvent.click(within(pop).getByRole("button", { name: "Save" }));
    expect(await within(pop).findByRole("alert")).toHaveTextContent("A recipe with this name already exists.");
    expect(postMock.mock.calls[0][1]).toEqual({ name: "cover_L · A1 mini 0.20mm", printer_id: 2 });
    expect(screen.getByTestId("save-recipe-popover")).toBeInTheDocument();
  });

  it("keeps the same rows before and after the recipe settings resolve", async () => {
    render(<Harness initial="recipe" />);
    fireEvent.change(screen.getByRole("combobox", { name: "Recipe" }), { target: { value: "9" } });
    expect(screen.getByTestId("skeleton-wall_loops")).toBeInTheDocument();
    const before = Array.from(screen.getByTestId("settings-table").querySelectorAll("[data-slot=settings-row]")).map((r) => r.getAttribute("data-testid"));
    await screen.findByText("4");
    expect(screen.queryByTestId("skeleton-wall_loops")).not.toBeInTheDocument();
    expect(Array.from(screen.getByTestId("settings-table").querySelectorAll("[data-slot=settings-row]")).map((r) => r.getAttribute("data-testid"))).toEqual(before);
  });

  it("hides Save as recipe without a file but keeps the 48px context row", () => {
    render(<Harness fileId={null} />);
    const ctx = screen.getByTestId("settings-context");
    expect(ctx).toHaveClass("h-12");
    expect(within(ctx).queryByRole("button", { name: "Save as recipe" })).not.toBeInTheDocument();
  });

  it("shows a taken profile name distinctly from a taken recipe name", async () => {
    postMock.mockImplementation(() =>
      Promise.reject(new ApiError(409, "profile_name_taken: a process profile named 'x' already exists")),
    );
    render(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: "Save as recipe" }));
    const pop = await screen.findByTestId("save-recipe-popover");
    fireEvent.click(within(pop).getByRole("button", { name: "Save" }));
    const alert = await within(pop).findByRole("alert");
    expect(alert).toHaveTextContent("A profile with this name already exists");
    expect(alert).not.toHaveTextContent("A recipe with this name");
  });

  it("resets the saved hint, preselected recipe and popover when the file changes", async () => {
    postMock.mockResolvedValue({ id: 12, name: "Saved A" });
    const { rerender } = render(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: "Save as recipe" }));
    const pop = await screen.findByTestId("save-recipe-popover");
    fireEvent.click(within(pop).getByRole("button", { name: "Save" }));
    expect(await screen.findByText('Saved as recipe "Saved A".')).toBeInTheDocument();
    rerender(<Harness fileId={6} />);
    expect(screen.queryByText('Saved as recipe "Saved A".')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: "Recipe" }));
    expect(screen.getByRole("combobox", { name: "Recipe" })).toHaveValue("");
  });

  it("locks everything for an already-sliced file", () => {
    render(<Harness initial="sliced" gcode />);
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("As sliced in OrcaSlicer");
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("No re-slice. Settings are locked.");
    expect(screen.queryByRole("checkbox", { name: /^Override/ })).not.toBeInTheDocument();
    expect(screen.getByText("Sends the exported slice unchanged.")).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "File settings" })).not.toBeInTheDocument();
  });

  it("shows a blocking mismatch inline on the printer row", () => {
    render(
      wrap(<PrintSettingsPanel
        fileName="x.3mf"
        fileId={1}
        base="file"
        available={{ file: true, recipe: true, sliced: false }}
        onBase={() => {}}
        embedded={EMBEDDED}
        overrides={{}}
        onOverrides={() => {}}
        printerBlock="File is set up for a 0.4 mm nozzle, the printer has 0.6 mm."
      />),
    );
    expect(screen.getByRole("alert")).toHaveTextContent("0.6 mm");
  });
});

describe("request fields", () => {
  it("base=file carries no recipe_id even when one was picked", () => {
    expect(sliceFields("file", 9, {})).toEqual({ base: "file" });
    expect(sliceFields("file", 9, { layer_height: 0.12 })).toEqual({ base: "file", overrides: { layer_height: 0.12 } });
  });
  it("base=recipe sends the recipe; as-sliced sends nothing", () => {
    expect(sliceFields("recipe", 9, {})).toEqual({ base: "recipe", recipe_id: 9 });
    expect(sliceFields("sliced", 9, { layer_height: 0.12 })).toEqual({});
  });
  it("drops an empty filament map", () => {
    expect(cleanOverrides({ filament_profile_ids: {} })).toBeUndefined();
  });
  it("flags a nozzle or model mismatch only when both sides are known", () => {
    expect(printerBlock(EMBEDDED, { model_key: "a1_mini", nozzle_mm: 0.4 })).toBeNull();
    expect(printerBlock(EMBEDDED, { model_key: "a1_mini", nozzle_mm: 0.6 })).toMatch(/0\.4 mm nozzle/);
    expect(printerBlock(EMBEDDED, { model_key: "p1s", nozzle_mm: 0.4 })).toMatch(/not this printer/);
    expect(printerBlock(EMBEDDED, { model_key: null, nozzle_mm: null })).toBeNull();
    expect(printerBlock({ ...EMBEDDED, printer_model_key: null }, { model_key: "p1s", nozzle_mm: 0.4 })).toBeNull();
  });
  it("an alias-resolved key (X1C) matches and does not block", () => {
    const x1c = { ...EMBEDDED, printer_settings_id: "Bambu Lab X1 Carbon 0.4 nozzle", printer_model_key: "x1c" };
    expect(printerBlock(x1c, { model_key: "x1c", nozzle_mm: 0.4 })).toBeNull();
  });
});
