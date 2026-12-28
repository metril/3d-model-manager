/** The "Hardware" row of an action: a chip per place with its pieces, and the
 * menu that starts placing. */
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { PlusIcon, SlidersHorizontalIcon, XIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAssemblyHoles } from "@/api/holes";
import type { AssemblyHole, GuideAction, GuidePlace, GuideStep, GuideVector } from "@/api/types";
import { useViewerState } from "@/components/model-detail/dock/viewerState";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { nativeSelectClass } from "@/components/ui/native-select";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { drawnHardware, slidePath, type DrawnHardware } from "@/components/viewer/guide/hardware";
import { cn } from "@/lib/utils";
import { useEditor } from "./context";
import { itemName, updateAction, updateStep, type DraftItem } from "./draft";
import { COMPACT, NumberInput, Row } from "./fields";
import { DIRECTIONS, readSimple, setSimple, type Direction } from "./paths";
import { along, placedIn, removePlace, updatePlace } from "./places";
import { Points } from "./Points";

/** Rows of pieces shown at a time. */
const PAGE = 50;

export function HardwareRow({ step, action }: { step: GuideStep; action: GuideAction }) {
  const { t } = useTranslation();
  const { draft } = useEditor();
  const places = action.places ?? [];
  return (
    <Row label={t("guideEditor.hardware")}>
      {places.map((place) => (
        <PlaceChip key={place.id} step={step} action={action} place={place} item={draft.items.find((i) => i.id === place.item)} />
      ))}
      <PlaceMenu step={step} action={action} />
    </Row>
  );
}

function PlaceMenu({ step, action }: { step: GuideStep; action: GuideAction }) {
  const { t } = useTranslation();
  const { draft, placing, setPlacing } = useEditor();
  const { assembly } = useViewerState();
  // Done and Esc take the focused control away: it comes back here.
  const trigger = useRef<HTMLButtonElement>(null);
  const was = useRef(false);
  const on = placing?.actionId === action.id;
  useEffect(() => {
    const button = trigger.current;
    const lost = button && button.ownerDocument.activeElement === button.ownerDocument.body;
    if (was.current && !on && lost) button.focus();
    was.current = on;
  }, [on]);
  const catalogue = draft.items.filter((i) => i.hardware_id != null);
  if (!catalogue.length) return <span className="text-xs text-muted-foreground">{t("guideEditor.places.addFirst")}</span>;
  if (!assembly) return null;
  const used = new Set(step.hardware.map((u) => u.item));
  const groups = [
    { label: t("guideEditor.places.thisStep"), items: catalogue.filter((i) => used.has(i.id)) },
    { label: t("guideEditor.places.elsewhere"), items: catalogue.filter((i) => !used.has(i.id)) },
  ].filter((g) => g.items.length);

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button ref={trigger} type="button" variant="outline" className={COMPACT} aria-pressed={on}>
          <PlusIcon />
          {t("guideEditor.places.place")}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-72">
        {groups.map((group) => (
          <DropdownMenuGroup key={group.label}>
            <DropdownMenuLabel>{group.label}</DropdownMenuLabel>
            {group.items.map((item) => {
              const drawn = drawnHardware(item) !== null;
              return (
                <DropdownMenuItem
                  key={item.id}
                  disabled={!drawn}
                  onSelect={() => setPlacing({ actionId: action.id, item: item.id, depth: 0, other: false, hole: null })}
                >
                  <span className="min-w-0 flex-1 truncate">{itemName(item)}</span>
                  {!drawn && <span className="shrink-0 text-xs">{t("guideEditor.places.noShape")}</span>}
                </DropdownMenuItem>
              );
            })}
          </DropdownMenuGroup>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function PlaceChip({
  step,
  action,
  place,
  item,
}: {
  step: GuideStep;
  action: GuideAction;
  place: GuidePlace;
  item: DraftItem | undefined;
}) {
  const { t } = useTranslation();
  const { edit } = useEditor();
  const { playback } = useViewerState();
  const { selected } = useSyncExternalStore(playback.subscribe, playback.getSnapshot);
  const marked = selected.includes(place.id);
  const name = item ? itemName(item) : place.item;
  return (
    <span
      className={cn(
        "flex h-7 max-w-full items-center gap-1 rounded-lg border bg-muted/50 pl-2 text-xs",
        marked ? "border-primary" : "border-border",
      )}
    >
      <button
        type="button"
        aria-pressed={marked}
        title={name}
        onClick={() => playback.select(marked ? [] : [place.id])}
        className={cn("min-w-0 truncate outline-none focus-visible:underline", marked && "underline")}
      >
        {name}
      </button>
      <span className="shrink-0 text-muted-foreground tabular-nums">× {place.at.length}</span>
      <Popover>
        <PopoverTrigger asChild>
          <Button type="button" variant="ghost" size="icon-xs" aria-label={t("guideEditor.places.edit", { name })} title={t("guideEditor.places.edit", { name })}>
            <SlidersHorizontalIcon />
          </Button>
        </PopoverTrigger>
        <PopoverContent align="end" collisionPadding={8} className="max-h-[min(32rem,70svh)] w-96 max-w-[calc(100vw-1rem)] gap-2 overflow-y-auto">
          <PlaceEditor step={step} action={action} place={place} item={item} />
        </PopoverContent>
      </Popover>
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        aria-label={t("guideEditor.removeNamed", { name })}
        onClick={() => edit((d) => removePlace(d, step, action.id, place.id))}
      >
        <XIcon />
      </Button>
    </span>
  );
}

/** The hole a seat is in, and how deep under its mouth. */
function holeOf(holes: AssemblyHole[], at: GuideVector, axis: GuideVector) {
  for (const hole of holes) {
    if (hole.axis[0] * axis[0] + hole.axis[1] * axis[1] + hole.axis[2] * axis[2] < 0.9999) continue;
    const off = [0, 1, 2].map((i) => hole.at[i] - at[i]);
    const depth = off[0] * axis[0] + off[1] * axis[1] + off[2] * axis[2];
    const side = Math.hypot(...off.map((v, i) => v - depth * axis[i]));
    if (side < 0.05 && Math.abs(depth) <= hole.depth + 1) return { hole, depth: Math.round(depth * 1000) / 1000 + 0 };
  }
  return null;
}

function PlaceEditor({
  step,
  action,
  place,
  item,
}: {
  step: GuideStep;
  action: GuideAction;
  place: GuidePlace;
  item: DraftItem | undefined;
}) {
  const { t } = useTranslation();
  const { edit, revisionId } = useEditor();
  const { holes } = useAssemblyHoles(revisionId, true);
  const [shown, setShown] = useState(PAGE);
  const change = (next: Partial<GuidePlace>, merge?: string) =>
    edit((d) => updateAction(d, step, action.id, (a) => updatePlace(a, place.id, next)), merge && `${merge}:${place.id}`);
  const hardware: DrawnHardware | null = item ? drawnHardware(item) : null;

  const axis = place.axis;
  const facing = (Object.keys(DIRECTIONS) as Direction[]).find((d) => DIRECTIONS[d].every((v, i) => Math.abs(v - axis[i]) < 1e-3));
  const found = place.at.map((at) => holeOf(holes, at, axis));
  const first = found[0];
  // Turning round keeps each piece in its hole, at the far end.
  const flip = () => {
    const other = axis.map((v) => -v + 0) as GuideVector;
    change({
      axis: other,
      at: place.at.map((at, i) => {
        const f = found[i];
        return f?.hole.through ? along(at, axis, 2 * f.depth - f.hole.depth) : at;
      }),
      path: null,
    });
  };

  const path = place.path ?? null;
  const simple = path && readSimple(path);
  const kind = !path ? "slide" : simple ? simple.direction : "points";
  const setKind = (to: string) => {
    if (to === "slide" || !hardware) return change({ path: null });
    const from = path ?? slidePath(axis, hardware);
    if (to === "points") {
      const mid = from[0].map((v, i) => (v + from[1][i]) / 2) as GuideVector;
      return change({ path: from.length > 2 ? from : [from[0], mid, from[from.length - 1]] });
    }
    const distance = (path && readSimple(path)?.distance) || Math.round(Math.hypot(...from[0]));
    change({ path: setSimple([[0, 0, 0], [0, 0, 0]], to as Direction, distance) });
  };

  const needs = placedIn(step, place.item);
  const listed = step.hardware.find((u) => u.item === place.item)?.quantity;

  return (
    <>
      <div className="grid grid-cols-[1.5rem_repeat(3,minmax(0,1fr))_1.75rem] items-center gap-1 text-xs text-muted-foreground">
        <span />
        <span>X</span>
        <span>Y</span>
        <span>Z</span>
        <span />
        {place.at.slice(0, shown).map((point, i) => (
          <div key={i} className="contents">
            <span className="tabular-nums">{i + 1}</span>
            {point.map((v, k) => (
              <NumberInput
                key={k}
                className="w-full"
                aria-label={t("guideEditor.places.pieceAxis", { n: i + 1, axis: "XYZ"[k] })}
                min={-100000}
                max={100000}
                value={v}
                onValue={(n) =>
                  n !== null &&
                  change({ at: place.at.map((p, j) => (j === i ? (p.map((c, a) => (a === k ? n : c)) as GuideVector) : p)) }, `at${i}${k}`)
                }
              />
            ))}
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              disabled={place.at.length === 1}
              aria-label={t("guideEditor.places.removePiece", { n: i + 1 })}
              onClick={() => change({ at: place.at.filter((_, j) => j !== i) })}
            >
              <XIcon />
            </Button>
          </div>
        ))}
      </div>
      <div className="flex gap-2">
        {place.at.length > shown && (
          <Button type="button" variant="ghost" className={COMPACT} onClick={() => setShown(shown + PAGE)}>
            {t("guideEditor.more")}
          </Button>
        )}
        <Button
          type="button"
          variant="outline"
          className={COMPACT}
          disabled={place.at.length >= 2000}
          onClick={() => {
            change({ at: [...place.at, place.at[place.at.length - 1]] });
            setShown(Math.max(shown, place.at.length + 1));
          }}
        >
          <PlusIcon />
          {t("guideEditor.places.addPiece")}
        </Button>
      </div>
      <Row label={t("guideEditor.places.facing")}>
        <select
          aria-label={t("guideEditor.places.facing")}
          className={cn(nativeSelectClass, COMPACT)}
          value={facing ?? "other"}
          onChange={(e) => {
            const to = e.target.value;
            if (to === "hole") {
              const near = holes.find((h) => Math.hypot(...h.at.map((v, i) => v - place.at[0][i])) <= h.d);
              if (near) change({ axis: near.axis, path: null });
            } else change({ axis: [...DIRECTIONS[to as Direction]] as GuideVector, path: null });
          }}
        >
          {!facing && <option value="other">{t("guideEditor.places.angled")}</option>}
          {(Object.keys(DIRECTIONS) as Direction[]).map((d) => (
            <option key={d} value={d}>
              {t(`guideEditor.places.sides.${d}`)}
            </option>
          ))}
          {holes.some((h) => Math.hypot(...h.at.map((v, i) => v - place.at[0][i])) <= h.d) && (
            <option value="hole">{t("guideEditor.places.fromHole")}</option>
          )}
        </select>
        <Button type="button" variant="outline" className={COMPACT} onClick={flip}>
          {t("guideEditor.places.flip")}
        </Button>
      </Row>
      <Row label={t("guideEditor.places.turn")}>
        <NumberInput
          aria-label={t("guideEditor.places.turn")}
          unit="°"
          min={-360}
          max={360}
          value={place.turn ?? 0}
          onValue={(turn) => turn !== null && change({ turn }, "turn")}
        />
      </Row>
      {first && (
        <Row label={t("guideEditor.places.depth")}>
          <NumberInput
            aria-label={t("guideEditor.places.depth")}
            unit="mm"
            min={-1000}
            max={1000}
            value={first.depth}
            onValue={(depth) =>
              depth !== null &&
              change({ at: place.at.map((at, i) => (found[i] ? along(at, axis, found[i]!.depth - depth) : at)) }, "depth")
            }
          />
        </Row>
      )}
      <Row label={t("guideEditor.places.path")}>
        <select aria-label={t("guideEditor.places.path")} className={cn(nativeSelectClass, COMPACT)} value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="slide">{t("guideEditor.places.slide")}</option>
          {(Object.keys(DIRECTIONS) as Direction[]).map((d) => (
            <option key={d} value={d}>
              {t(`guideEditor.directions.${d}`)}
            </option>
          ))}
          <option value="points">{t("guideEditor.points")}</option>
        </select>
        {kind === "points" && path && <Points path={path} onChange={(next) => change({ path: next }, "points")} />}
        {simple && (
          <NumberInput
            aria-label={t("guideEditor.distance")}
            unit="mm"
            min={0.001}
            max={100000}
            value={simple.distance}
            onValue={(n) => n !== null && change({ path: setSimple(path, simple.direction, n) }, "distance")}
          />
        )}
      </Row>
      <Button
        type="button"
        variant="outline"
        disabled={listed === needs}
        onClick={() =>
          edit((d) =>
            updateStep(d, step, (s) => ({
              ...s,
              hardware: s.hardware.some((u) => u.item === place.item)
                ? s.hardware.map((u) => (u.item === place.item ? { ...u, quantity: needs } : u))
                : [...s.hardware, { item: place.item, quantity: needs }],
            })),
          )
        }
      >
        {t("guideEditor.places.useQuantity", { n: needs })}
      </Button>
    </>
  );
}
