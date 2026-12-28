/** Above and below the 3D view while hardware is placed: the count, what the
 * hole search says, and the keyboard's way to the same clicks. */
import { useCallback, useEffect, useMemo } from "react";
import { ChevronLeftIcon, ChevronRightIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAssemblyHoles } from "@/api/holes";
import type { AssemblyHole, GuideStep } from "@/api/types";
import { useViewerState } from "@/components/model-detail/dock/viewerState";
import { Button } from "@/components/ui/button";
import { drawnHardware } from "@/components/viewer/guide/hardware";
import { useEditor } from "./context";
import { itemName } from "./draft";
import { COMPACT, NumberInput } from "./fields";
import { addPieces, holeSeat, likeHoles, occupied, placedIn, type Seat } from "./places";

export function PlacingStatus({ step }: { step: GuideStep }) {
  const { t } = useTranslation();
  const { draft, placing, setPlacing, revisionId } = useEditor();
  const search = useAssemblyHoles(revisionId, placing !== null);

  // Esc ends, unless a field, menu or dialog has it.
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if ((event.target as Element).closest?.('[role="dialog"],[role="menu"],input,select,textarea')) return;
      setPlacing(null);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setPlacing]);

  if (!placing) return null;
  const item = draft.items.find((i) => i.id === placing.item);
  const placed = placedIn(step, placing.item);
  const needs = step.hardware.filter((u) => u.item === placing.item).reduce((n, u) => n + u.quantity, 0);
  const count = needs
    ? t("guideEditor.places.placedNeeds", { n: placed, needs })
    : t("guideEditor.places.placed", { n: placed });
  const holes = search.failedToLoad
    ? t("guideEditor.places.holesError")
    : search.loading
      ? t("guideEditor.places.finding")
      : [
          search.pending && t("guideEditor.places.pending", { count: search.pending }),
          search.failed && t("guideEditor.places.failed", { count: search.failed }),
          search.incomplete && t("guideEditor.places.incomplete", { count: search.incomplete }),
        ]
          .filter(Boolean)
          .join(" · ") || (search.holes.length ? "" : t("guideEditor.places.noHoles"));
  const line = [item && itemName(item), count, holes].filter(Boolean).join(" · ");

  return (
    <>
      <p className="min-w-0 flex-1 truncate text-xs" role="status" title={line}>
        {item && <span className="max-sm:hidden">{itemName(item)} · </span>}
        <span className="font-medium">{count}</span>
        {holes && <span className="text-muted-foreground"> · {holes}</span>}
      </p>
      {search.failedToLoad && (
        <Button type="button" variant="outline" className={COMPACT} onClick={search.retry}>
          {t("common.retry")}
        </Button>
      )}
      <Button type="button" className={COMPACT} onClick={() => setPlacing(null)}>
        {t("guideEditor.done")}
      </Button>
    </>
  );
}

export function PlacingControls({ step }: { step: GuideStep }) {
  const { t } = useTranslation();
  const { draft, edit, placing, setPlacing, revisionId } = useEditor();
  const { assembly, playback } = useViewerState();
  const search = useAssemblyHoles(revisionId, placing !== null);
  const motions = assembly?.scene.guide?.motions;
  const instances = assembly?.scene.instances;
  // Holes of the parts that show in this action.
  const holes = useMemo(() => {
    const hidden = new Set(
      instances?.filter((i) => motions?.get(i.id)?.phase === "hidden").map((i) => `${i.componentId}|${i.index}`),
    );
    return search.holes.filter((h) => !hidden.has(`${h.component}|${h.placement}`));
  }, [search.holes, instances, motions]);

  const item = draft.items.find((i) => i.id === placing?.item);
  const hardware = item && drawnHardware(item);
  const actionId = placing?.actionId;
  const places = step.actions.find((a) => a.id === actionId)?.places;

  const add = useCallback(
    (seats: Seat[]) => {
      if (actionId && item) edit((d) => addPieces(d, step, actionId, item.id, seats));
    },
    [edit, step, actionId, item],
  );

  // The action is held as it ends, where its pieces and parts rest.
  useEffect(() => {
    playback.seek(1);
  }, [playback, actionId]);

  const key = JSON.stringify(hardware);
  useEffect(() => {
    if (!placing || !key) return;
    const drawn = JSON.parse(key);
    playback.setPlacer({
      hardware: drawn,
      holes,
      seat: (hole) => holeSeat(hole, placing.other, placing.depth),
      cursor: placing.hole,
      place: (seat, hole) => {
        add([seat]);
        if (hole !== placing.hole) setPlacing({ ...placing, hole });
      },
    });
  }, [playback, placing, key, holes, add, setPlacing]);
  useEffect(() => () => playback.setPlacer(null), [playback]);

  if (!placing) return null;
  const same = (a: AssemblyHole, b: AssemblyHole) =>
    a.component === b.component && a.placement === b.placement && a.at.every((v, i) => v === b.at[i]);
  const chosen = placing.hole;
  const at = chosen ? holes.findIndex((h) => same(h, chosen)) : -1;
  const step_ = (by: number) => {
    const next = at < 0 ? (by > 0 ? 0 : holes.length - 1) : (at + by + holes.length) % holes.length;
    setPlacing({ ...placing, hole: holes[next] });
  };
  const free = (seat: Seat) => !occupied(places ?? [], seat);
  const seat = at < 0 ? null : holeSeat(holes[at], placing.other, placing.depth);
  const here = seat && free(seat) ? seat : null;
  const alike = at < 0 ? [] : likeHoles(holes, holes[at]).map((h) => holeSeat(h, placing.other, placing.depth)).filter(free);

  return (
    <div className="flex h-full items-center gap-2 overflow-x-auto p-0.5 text-xs">
      <Button type="button" variant="outline" size="icon" disabled={!holes.length} aria-label={t("guideEditor.places.previousHole")} title={t("guideEditor.places.previousHole")} onClick={() => step_(-1)}>
        <ChevronLeftIcon />
      </Button>
      <span className="w-20 shrink-0 text-center tabular-nums" aria-live="polite">
        {t("guideEditor.places.hole", { n: at < 0 ? "–" : at + 1, total: holes.length })}
      </span>
      <Button type="button" variant="outline" size="icon" disabled={!holes.length} aria-label={t("guideEditor.places.nextHole")} title={t("guideEditor.places.nextHole")} onClick={() => step_(1)}>
        <ChevronRightIcon />
      </Button>
      {/* `aria-disabled`: a disabled button would drop the keyboard's focus. */}
      <Button type="button" variant="outline" className={COMPACT} aria-disabled={!here} onClick={() => here && add([here])}>
        {t("guideEditor.places.placeHere")}
      </Button>
      <Button type="button" variant="outline" className={COMPACT} aria-disabled={!alike.length} onClick={() => add(alike)}>
        {t("guideEditor.places.allLike", { n: alike.length })}
      </Button>
      <Button
        type="button"
        variant="outline"
        className={COMPACT}
        aria-pressed={placing.other}
        title={t("guideEditor.places.otherEndHint")}
        disabled={!holes.some((h) => h.through)}
        onClick={() => setPlacing({ ...placing, other: !placing.other })}
      >
        {/* The mark, not the colour, says it is on. */}
        <span className={placing.other ? "" : "invisible"}>✓</span>
        {t("guideEditor.places.otherEnd")}
      </Button>
      <label className="flex shrink-0 items-center gap-1">
        {t("guideEditor.places.depth")}
        <NumberInput unit="mm" min={-1000} max={1000} value={placing.depth} onValue={(n) => n !== null && setPlacing({ ...placing, depth: n })} />
      </label>
    </div>
  );
}
