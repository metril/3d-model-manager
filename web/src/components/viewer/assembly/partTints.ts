/** Colours of an assembly's parts. STL files carry none: a part gets one of its
 * own to tell it from its neighbours, or the colour the guide says it is
 * printed in. */
import type { AssemblyComponent } from "@/api/assemblies";
import type { GuidePart } from "@/api/types";

export type PartColorMode = "part" | "printed";
export const PART_COLOR_MODES: readonly PartColorMode[] = ["part", "printed"];

/** Mid tones, clear of the blue that marks a selected or new part. */
const TINTS = ["#cf8f7c", "#6fa89c", "#d8b878", "#9a8dbf", "#8fae7b", "#bf8aa5", "#b0957a", "#86b4bd", "#b0b979", "#c58386", "#b59dc6", "#8e9cae"];

const NAMED: [RegExp, string][] = [
  [/clear|transparent|natural/, "#dbe7ec"],
  [/black/, "#4a4e55"],
  [/white/, "#f2f2f0"],
  [/gr[ae]y|silver/, "#8f959d"],
  [/red/, "#c93a36"],
  [/orange/, "#e8812e"],
  [/yellow|gold/, "#e2b93b"],
  [/green/, "#3f9b50"],
  [/blue/, "#3f74c9"],
  [/purple|violet/, "#7e55b8"],
  [/pink|magenta/, "#d8609c"],
  [/brown/, "#7a5236"],
];

export function printedColor(text: string | null | undefined): string | undefined {
  if (!text) return undefined;
  const hex = /#[0-9a-f]{6}/i.exec(text)?.[0];
  if (hex) return hex;
  // The first one named: "clear sheet, black grid" is clear.
  const found = NAMED.map(([re, value]) => ({ at: text.toLowerCase().search(re), value })).filter((f) => f.at >= 0);
  return found.sort((a, b) => a.at - b.at)[0]?.value;
}

const UNKNOWN = "#8b9099";
const refKey = (ref: { path: string; part?: string | null }) => `${ref.path}#${ref.part ?? ""}`;

/** Past the first round the tints repeat, darker then lighter. */
function tint(i: number): string {
  const base = TINTS[i % TINTS.length];
  const shift = [0, -38, 28][Math.floor(i / TINTS.length) % 3];
  const channel = (at: number) =>
    Math.min(255, Math.max(0, parseInt(base.slice(at, at + 2), 16) + shift)).toString(16).padStart(2, "0");
  return `#${channel(1)}${channel(3)}${channel(5)}`;
}

/** By component id. Copies of one file share a tint. */
export function partTints(
  components: AssemblyComponent[],
  mode: PartColorMode,
  printed: Pick<GuidePart, "ref" | "color">[],
): Map<string, string> {
  const known = new Map(printed.map((p) => [refKey(p.ref), printedColor(p.color)]));
  const files = [...new Set(components.map((c) => refKey(c.ref)))];
  return new Map(
    components.map((c) => {
      const key = refKey(c.ref);
      return [c.id, mode === "printed" ? (known.get(key) ?? UNKNOWN) : tint(files.indexOf(key))];
    }),
  );
}
