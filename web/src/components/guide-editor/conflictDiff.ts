/** What differs between two versions of a step, or of a whole guide, as short
 * lines for the save conflict. */
import type { DraftItem } from "./draft";
import { makerName } from "@/lib/hardware";
import type { TFunction } from "i18next";

import type { GuideAction, GuideStep } from "@/api/types";
import { changedFields, clashingFields } from "./patch";
import { readSimple } from "./paths";

export interface DiffRow {
  key: string;
  label: string;
  mine: string;
  theirs: string;
}

export interface Names {
  part: (id: string) => string;
  item: (id: string) => string;
  component: (id: string) => string;
}

const NONE = "—";

/** Without the nulls a server writes for what was never set. */
const bare = (value: unknown) => JSON.stringify(value ?? null, (_key, v) => (v === null ? undefined : v));

function movement(action: GuideAction, names: Names, t: TFunction): string {
  return action.moves
    .map((move) => {
      const simple = readSimple(move.path);
      const way = simple
        ? `${t(`guideEditor.directions.${simple.direction}`)} ${simple.distance} mm`
        : move.path.map((p) => p.join(" ")).join(" → ");
      return `${placed(move, names)}: ${way}`;
    })
    .join("\n");
}

function placed({ component, placements }: { component: string; placements?: number[] | null }, names: Names): string {
  return names.component(component) + (placements ? ` (${placements.map((i) => i + 1).join(", ")})` : "");
}

/** Spots shown per place. */
const SPOTS = 4;

/** What an action places. Against the other side, a place also says what is
 * its own, so two that differ never read the same. */
function placing(action: GuideAction, names: Names, other?: GuideAction): string {
  return (action.places ?? [])
    .map((place) => {
      const theirs = other?.places?.find((p) => p.id === place.id);
      const taken = new Set(theirs?.at.map((p) => p.join(" ")));
      const spots = place.at.map((p) => p.join(" ")).filter((p) => !taken.has(p));
      const own = (key: "axis" | "turn" | "path") => theirs && bare(place[key]) !== bare(theirs[key]);
      return [
        `${names.item(place.item)} × ${place.at.length}`,
        spots.length ? spots.slice(0, SPOTS).join(", ") + (spots.length > SPOTS ? ", …" : "") : "",
        own("axis") ? `⊥ ${place.axis.join(" ")}` : "",
        own("turn") ? `${place.turn ?? 0}°` : "",
        own("path") ? (place.path?.map((p) => p.join(" ")).join(" → ") ?? "") : "",
      ]
        .filter(Boolean)
        .join(" · ");
    })
    .join("\n");
}

/** An action's aspects, each as text. */
function aspects(action: GuideAction, names: Names, t: TFunction, other?: GuideAction) {
  const camera = action.camera;
  return {
    text: action.text,
    adds: action.adds.length ? t("guideEditor.diff.adds", { what: action.adds.map((a) => placed(a, names)).join(", ") }) : "",
    moves: action.moves.length ? t("guideEditor.diff.moves", { what: movement(action, names, t) }) : "",
    places: action.places?.length
      ? t("guideEditor.diff.places", { what: placing(action, names, other) })
      : "",
    camera: camera ? t("guideEditor.diff.view", { what: camera.direction.join(" ") }) : "",
  };
}

/** Everything a step says, field by field. */
function fields(step: GuideStep, names: Names, t: TFunction): [string, string, string][] {
  const lines = <T,>(list: T[], line: (x: T) => string) => list.map(line).join("\n");
  return [
    ["title", t("guideEditor.title"), step.title],
    ["text", t("guideEditor.text"), step.text ?? ""],
    ["time", t("guideEditor.time"), step.minutes == null ? "" : `${step.minutes} min`],
    ["difficulty", t("guideEditor.difficulty"), step.difficulty ? t(`guidePage.difficulty.${step.difficulty}`) : ""],
    ["warnings", t("guideEditor.diff.warnings"), lines(step.warnings, (w) => w)],
    ["parts", t("guideEditor.diff.parts"), lines(step.parts, (u) => `${names.part(u.part)} × ${u.quantity}`)],
    [
      "hardware",
      t("guideEditor.diff.hardware"),
      lines(step.hardware, (u) => `${names.item(u.item)} × ${u.quantity}${u.where ? ` (${u.where})` : ""}`),
    ],
    ["photos", t("guideEditor.diff.photos"), lines(step.photos, (p) => p.path.split("/").pop() + (p.caption ? `: ${p.caption}` : ""))],
  ];
}

function actionRows(
  mine: GuideAction[],
  theirs: GuideAction[],
  names: { mine: Names; theirs: Names },
  t: TFunction,
): DiffRow[] {
  const other = new Map(theirs.map((a) => [a.id, a]));
  const rows: DiffRow[] = [];
  const row = (key: string, n: number, a: string, b: string) =>
    rows.push({ key, label: t("guideEditor.actionNumber", { n }), mine: a || NONE, theirs: b || NONE });
  const whole = (a: GuideAction, who: Names) => Object.values(aspects(a, who, t)).filter(Boolean).join("\n");
  mine.forEach((action, i) => {
    const match = other.get(action.id);
    if (!match) return row(action.id, i + 1, whole(action, names.mine), "");
    const a = aspects(action, names.mine, t, match);
    const b = aspects(match, names.theirs, t, action);
    const keys = (Object.keys(a) as (keyof typeof a)[]).filter((k) =>
      k === "camera" || k === "places" ? bare(action[k]) !== bare(match[k]) : a[k] !== b[k],
    );
    const side = (all: typeof a) => keys.map((k) => all[k] || (k === "camera" ? t("guideEditor.diff.ownView") : "")).filter(Boolean).join("\n");
    if (keys.length) row(action.id, i + 1, side(a), side(b));
  });
  const own = new Set(mine.map((a) => a.id));
  theirs.forEach((action, i) => {
    if (!own.has(action.id)) row(action.id, i + 1, "", whole(action, names.theirs));
  });
  const shared = (list: GuideAction[], has: { has: (id: string) => boolean }) => list.filter((a) => has.has(a.id));
  const kept = shared(mine, other).map((a) => a.id);
  const order = shared(theirs, own).map((a) => a.id);
  if (kept.join() !== order.join()) {
    const text = (list: GuideAction[]) => list.map((a, i) => `${i + 1}. ${a.text}`).join("\n");
    rows.push({ key: "order", label: t("guideEditor.diff.order"), mine: text(mine), theirs: text(theirs) });
  }
  return rows;
}

/**
 * `null` is the side that deleted the step: the rows are then what the other
 * one changed since `base` (all it says, without one).
 */
export function stepRows(
  mine: GuideStep | null,
  theirs: GuideStep | null,
  base: GuideStep | undefined,
  names: { mine: Names; theirs: Names },
  t: TFunction,
): DiffRow[] {
  const kept = mine ?? theirs;
  if (!kept) return [];
  if (!mine || !theirs) {
    const side = mine ? names.mine : names.theirs;
    const empty: GuideStep = { id: kept.id, title: "", warnings: [], photos: [], hardware: [], parts: [], actions: [] };
    const deleted = t("guideEditor.diff.deleted");
    const both = { mine: side, theirs: side };
    return stepRows(base ?? empty, kept, undefined, both, t).map((r) => ({
      ...r,
      mine: mine ? r.theirs : deleted,
      theirs: mine ? deleted : r.theirs,
    }));
  }
  const other = fields(theirs, names.theirs, t);
  return [
    ...fields(mine, names.mine, t).flatMap(([key, label, value], i) =>
      value === other[i][2] ? [] : [{ key, label, mine: value || NONE, theirs: other[i][2] || NONE }],
    ),
    ...actionRows(mine.actions, theirs.actions, names, t),
  ];
}

export interface GuideSides {
  sections: string[];
  steps: string[];
  parts: string[];
  items: string[];
  tools: string[];
  notes: string[];
}

/** Two guides written from nothing: how many of each, and which. */
export function guideRows(mine: GuideSides, theirs: GuideSides, t: TFunction): DiffRow[] {
  const cell = (list: string[]) => (list.length ? `${list.length}\n${list.join("\n")}` : NONE);
  const labels: [keyof GuideSides, string][] = [
    ["sections", t("guideEditor.diff.sections")],
    ["steps", t("guidePage.steps")],
    ["parts", t("guideEditor.printedParts")],
    ["items", t("guideEditor.diff.bought")],
    ["tools", t("guideEditor.tools")],
    ["notes", t("guidePage.notes")],
  ];
  return labels.flatMap(([key, label]) =>
    mine[key].length || theirs[key].length ? [{ key, label, mine: cell(mine[key]), theirs: cell(theirs[key]) }] : [],
  );
}

/** A list entry, or a section's title, changed on both sides: the fields both
 * changed; with one side deleted, what the other changed. */
export function entryRows(
  base: object,
  mine: object | undefined,
  theirs: object | undefined,
  t: TFunction,
): DiffRow[] {
  const kept = mine ?? theirs;
  if (!kept) return [];
  const keys = mine && theirs ? clashingFields(base, mine, theirs) : changedFields(base, kept);
  const text = (entry: object | undefined, key: string) => {
    if (!entry) return t("guideEditor.diff.deleted");
    const value = (entry as Record<string, unknown>)[key];
    if (value == null || value === "") return NONE;
    if (key === "ref") {
      const ref = value as { path: string; part?: string | null };
      return ref.part ? `${ref.path} · ${ref.part}` : ref.path;
    }
    if (key === "hardware_id") return (entry as { hardware?: { name?: string } }).hardware?.name ?? String(value);
    if (key === "source_id") {
      const source = (entry as DraftItem).source;
      return source ? makerName(t, source) : String(value);
    }
    return String(value);
  };
  return keys.map((key) => ({
    key,
    label: t(`guideEditor.diff.field.${key}`, { defaultValue: key }),
    mine: text(mine, key),
    theirs: text(theirs, key),
  }));
}
