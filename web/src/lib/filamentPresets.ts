/** Bambu/Orca generic filament presets: `filament_id` (what a tray reports as `tray_info_idx`)
 * with its default nozzle range. Mirrors backend `printers/filament_ids.py`. */
export interface FilamentPreset {
  id: string;
  name: string;
  material: string;
  min: number;
  max: number;
}

const G = (id: string, material: string, min: number, max: number): FilamentPreset => ({
  id,
  name: `Generic ${material}`,
  material,
  min,
  max,
});

export const FILAMENT_PRESETS: FilamentPreset[] = [
  G("GFL99", "PLA", 190, 230),
  G("GFG99", "PETG", 220, 260),
  G("GFB99", "ABS", 240, 280),
  G("GFB98", "ASA", 240, 280),
  G("GFU99", "TPU", 200, 240),
  G("GFN99", "PA", 260, 300),
  G("GFC99", "PC", 250, 290),
  G("GFS99", "PVA", 190, 230),
  G("GFS98", "HIPS", 230, 270),
  G("GFL98", "PLA-CF", 210, 250),
  G("GFG98", "PETG-CF", 230, 270),
  G("GFN98", "PA-CF", 260, 300),
  G("GFG97", "PCTG", 220, 260),
  G("GFP99", "PE", 200, 240),
  G("GFP97", "PP", 200, 240),
];

/** The generic preset for a material (case-insensitive), if any. */
export function genericPreset(material: string): FilamentPreset | undefined {
  const m = material.trim().toUpperCase();
  return FILAMENT_PRESETS.find((p) => p.material.toUpperCase() === m);
}
