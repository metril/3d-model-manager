/// <reference types="node" />
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import { PROFILE_LABELS, isCompactText, labelFor, unitOf } from "@/lib/profileLabels";

describe("profile labels", () => {
  it("covers every key of the backend section map", () => {
    const src = readFileSync(resolve(__dirname, "../../../backend/app/services/profile_sections.py"), "utf8");
    const keys = new Set([...src.matchAll(/"([a-z][A-Za-z0-9_]*)"/g)].map((m) => m[1]));
    expect(keys.size).toBeGreaterThan(300);
    expect([...keys].filter((k) => !["tab", "group", "keys"].includes(k) && !(k in PROFILE_LABELS))).toEqual([]);
  });

  it("uses Orca's labels and units", () => {
    expect(labelFor("filament_flow_ratio")).toBe("Flow ratio");
    expect(labelFor("pressure_advance")).toBe("Pressure advance (K)");
    expect(unitOf("filament_max_volumetric_speed")).toBe("mm³/s");
    expect(unitOf("fan_min_speed")).toBe("%");
    expect(unitOf("filament_cost")).toBe("/ kg");
    expect(labelFor("hot_plate_temp")).toBe("High Temp Plate");
  });

  it("falls back to a humanized key", () => {
    expect(labelFor("some_new_key")).toBe("Some new key");
    expect(unitOf("some_new_key")).toBeNull();
  });

  it("keeps short enum-like strings compact and names/conditions full", () => {
    expect(isCompactText("filament_vendor", "SUNLU")).toBe(true);
    expect(isCompactText("filament_settings_id", "SUNLU")).toBe(false);
    expect(isCompactText("compatible_printers_condition", "")).toBe(false);
    expect(isCompactText("x", "a very long string value")).toBe(false);
  });
});
