import { fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import type { EmbeddedSettings } from "@/api/slicing";
import type { PrintRecipe, SettingOverrides } from "@/api/types";
import { PrintSettingsPanel } from "@/components/print/PrintSettingsPanel";
import { cleanOverrides, printerBlock, sliceFields, type SettingsBase } from "@/components/print/printSettings";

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

function Harness({
  initial = "file",
  onChange,
  overrides: seed = {},
  gcode = false,
}: {
  initial?: SettingsBase;
  onChange?: (o: SettingOverrides) => void;
  overrides?: SettingOverrides;
  gcode?: boolean;
}) {
  const [base, setBase] = useState<SettingsBase>(initial);
  const [ov, setOv] = useState<SettingOverrides>(seed);
  return (
    <PrintSettingsPanel
      fileName="cover_L.3mf"
      base={base}
      available={{ file: !gcode, recipe: !gcode, sliced: gcode }}
      onBase={setBase}
      embedded={EMBEDDED}
      recipe={RECIPE}
      recipeFilaments={["SUNLU PLA+ @BBL A1M"]}
      overrides={ov}
      onOverrides={(o) => {
        setOv(o);
        onChange?.(o);
      }}
      printerName="Printer A"
      filamentOptions={[{ profileId: 7, label: "Bambu PLA Basic", colour: "#e5e7eb", note: "AMS 1·2" }]}
      recipePicker={<div data-testid="picker">picker</div>}
    />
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
    fireEvent.click(screen.getByRole("button", { name: "Override Infill density" }));
    expect(onChange).toHaveBeenLastCalledWith({ sparse_infill_density: "15%" });
    fireEvent.change(screen.getByLabelText("Infill density"), { target: { value: "40" } });
    expect(onChange).toHaveBeenLastCalledWith({ sparse_infill_density: "40%" });
    const row = screen.getByTestId("setting-row-infill");
    expect(screen.getByTestId("source-infill")).toHaveTextContent("Override");
    expect(row.querySelector("s")).toHaveTextContent("15%");
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("cover_L.3mf settings · 1 override");
    fireEvent.click(within(row).getByRole("button", { name: "Reset Infill density" }));
    expect(onChange).toHaveBeenLastCalledWith({});
    expect(screen.getByTestId("source-infill")).toHaveTextContent("File");
  });

  it("overrides a filament slot with the first spool option and notes the re-slice", () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    fireEvent.click(screen.getByRole("button", { name: "Override Filament (spool)" }));
    expect(onChange).toHaveBeenLastCalledWith({ filament_profile_ids: { "0": 7 } });
    const row = screen.getByTestId("setting-row-filament-0");
    expect(row).toHaveTextContent("re-slices");
    expect(row.querySelector("s")).toHaveTextContent("SUNLU PLA+ 2.0 @BBL A1M");
  });

  it("makes the recipe an explicit choice and shows differing values against the file", () => {
    render(<Harness />);
    expect(screen.queryByTestId("picker")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: "Recipe" }));
    expect(screen.getByTestId("picker")).toBeInTheDocument();
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("Recipe: Generic PLA 0.2mm");
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("differ from the file.");
    expect(screen.getByTestId("source-layer_height")).toHaveTextContent("Recipe");
    expect(screen.getByTestId("setting-row-layer_height").querySelector("s")).toHaveTextContent("0.2 mm");
    expect(screen.getByText("Replaces the file's settings.")).toBeInTheDocument();
  });

  it("locks everything for an already-sliced file", () => {
    render(<Harness initial="sliced" gcode />);
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("As sliced in OrcaSlicer");
    expect(screen.getByTestId("print-settings-banner")).toHaveTextContent("No re-slice. Settings are locked.");
    expect(screen.queryByRole("button", { name: /^Override/ })).not.toBeInTheDocument();
    expect(screen.getByText("Sends the exported slice unchanged.")).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "File settings" })).not.toBeInTheDocument();
  });

  it("shows a blocking mismatch inline on the printer row", () => {
    render(
      <PrintSettingsPanel
        fileName="x.3mf"
        base="file"
        available={{ file: true, recipe: true, sliced: false }}
        onBase={() => {}}
        embedded={EMBEDDED}
        overrides={{}}
        onOverrides={() => {}}
        printerBlock="File is set up for a 0.4 mm nozzle, the printer has 0.6 mm."
      />,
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
