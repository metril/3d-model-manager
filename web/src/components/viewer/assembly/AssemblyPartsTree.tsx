import { EyeIcon, EyeOffIcon, RotateCcwIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { AssemblyComponent, AssemblyGroup } from "@/api/assemblies";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { AssemblyViewState, NodeRef } from "@/components/viewer/assembly/useAssemblyView";
import { PART_COLOR_MODES } from "@/components/viewer/assembly/partTints";
import { SegmentedControl } from "@/components/viewer/SegmentedControl";
import { FilamentChip } from "@/components/ui/filament-chip";
import { cn } from "@/lib/utils";

/** Groups and components: point to find one in 3D, press to keep it marked, hide
 * it, colour it, or show only it. Component state badges; a part
 * that isn't drawn is still listed. */
export function AssemblyPartsTree({ state }: { state: AssemblyViewState }) {
  const { t } = useTranslation();
  const { groups, components } = state.doc;
  const motions = state.scene.guide?.motions;
  /** Guide: added in a later step, so there is nothing to hide yet. */
  const later = new Set(
    motions
      ? components
          .filter((c) => {
            const own = state.scene.instances.filter((i) => i.componentId === c.id);
            return own.length > 0 && own.every((i) => motions.get(i.id)?.phase === "hidden");
          })
          .map((c) => c.id)
      : [],
  );
  const shown = components.filter((c) => !state.hidden.has(c.id) && !later.has(c.id)).length;

  const row = (ref: NodeRef, name: string, depth: number, component?: AssemblyComponent) => {
    const ids = state.under(ref);
    const badge = component && state.badges.get(component.id);
    const drawn = ids.some((id) => state.scene.instances.some((i) => i.componentId === id));
    const off = ids.length > 0 && ids.every((id) => state.hidden.has(id));
    const solo = state.isolated?.id === ref.id && state.isolated.kind === ref.kind;
    const selected = state.selectedRef?.id === ref.id && state.selectedRef.kind === ref.kind;
    const waiting = ids.length > 0 && ids.every((id) => later.has(id));
    const live = drawn && !waiting;
    const color = component && state.colors.get(component.id);
    const copies = component?.placements?.length ?? 1;
    return (
      <div
        className="group/row flex items-center gap-1"
        style={{ paddingLeft: depth * 12 }}
        onPointerEnter={() => live && state.point(ref)}
        onPointerLeave={() => state.point(null)}
      >
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          className={cn(!live && "invisible")}
          aria-pressed={!off}
          title={t(off ? "viewer.assembly.showTip" : "viewer.assembly.hideTip")}
          aria-label={t(off ? "viewer.assembly.show" : "viewer.assembly.hide", { name })}
          onClick={() => state.toggleHidden(ref)}
        >
          {off ? <EyeOffIcon className="text-muted-foreground" /> : <EyeIcon />}
        </Button>
        {component && !state.canPick && (
          <span
            className={cn("inline-flex size-6 shrink-0 items-center justify-center", (off || waiting) && "opacity-40")}
          >
            <FilamentChip color={color ?? "#cccccc"} />
          </span>
        )}
        {component && state.canPick && (
          <label
            title={t("viewer.assembly.colorTip")}
            className={cn(
              "relative inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-full hover:bg-muted focus-within:ring-2 focus-within:ring-ring/50",
              (off || waiting) && "opacity-40",
            )}
          >
            <FilamentChip color={color ?? "#cccccc"} />
            <input
              type="color"
              aria-label={t("mdRail.colorFor", { path: name })}
              value={color ?? "#cccccc"}
              onChange={(event) => state.pick(component.id, event.target.value)}
              className="absolute inset-0 h-full w-full cursor-pointer opacity-0"
            />
          </label>
        )}
        <button
          type="button"
          aria-pressed={selected}
          onClick={() => state.select(ref)}
          title={name}
          className={cn(
            "flex h-7 min-w-0 flex-1 items-center gap-1.5 rounded-sm px-1.5 text-left text-xs outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50",
            selected && "bg-muted",
            !component && "font-medium",
            (off || waiting) && "text-muted-foreground",
          )}
        >
          <span className="truncate">{name}</span>
          {copies > 1 && <span className="shrink-0 text-muted-foreground">×{copies}</span>}
          {badge && (
            <Badge variant={badge === "failed" || badge === "missing" ? "destructive" : "outline"} className="ml-auto shrink-0">
              {t(`viewer.assembly.badge.${badge}`)}
            </Badge>
          )}
        </button>
        {component && state.canPick && state.picked.has(component.id) && (
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={t("mdRail.resetColorFor", { path: name })}
            title={t("mdRail.resetColor")}
            onClick={() => state.pick(component.id, null)}
          >
            <RotateCcwIcon />
          </Button>
        )}
        <Button
          type="button"
          variant={solo ? "default" : "outline"}
          size="sm"
          // Its room is kept, so nothing shifts when it appears.
          className={cn(
            "w-12 px-0",
            waiting && "hidden",
            !drawn && "invisible",
            !solo && "opacity-0 group-focus-within/row:opacity-100 group-hover/row:opacity-100 [@media(hover:none)]:opacity-100",
          )}
          aria-pressed={solo}
          aria-label={t("viewer.assembly.isolate", { name })}
          title={t(solo ? "viewer.assembly.showAll" : "viewer.assembly.onlyTip")}
          onClick={() => state.toggleIsolated(ref)}
        >
          {t("viewer.assembly.only")}
        </Button>
        {waiting && <span className="w-12 shrink-0 text-center text-xs text-muted-foreground">{t("viewer.assembly.later")}</span>}
      </div>
    );
  };

  const branch = (parent: string | null, depth: number): React.ReactNode => (
    <>
      {groups
        .filter((g: AssemblyGroup) => (g.parent ?? null) === parent)
        .map((g) => (
          <li key={`g:${g.id}`}>
            {row({ id: g.id, kind: "group" }, g.name, depth)}
            <ul>{branch(g.id, depth + 1)}</ul>
          </li>
        ))}
      {components
        .filter((c) => (c.group ?? null) === parent)
        .map((c) => (
          <li key={`c:${c.id}`}>{row({ id: c.id, kind: "component" }, c.name, depth, c)}</li>
        ))}
    </>
  );

  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center justify-between">
        <span className="px-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">{t("viewer.assembly.parts")}</span>
        <span className="mr-auto pl-1 text-xs text-muted-foreground tabular-nums">{t("viewer.assembly.shown", { n: shown, total: components.length })}</span>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className={cn(!state.canShowAll && "invisible")}
          onClick={state.showAll}
        >
          {t("viewer.assembly.showAll")}
        </Button>
      </div>
      {state.hasPrinted && (
        <div className="flex items-center justify-between gap-2 px-1 pb-1">
          <span className="text-xs text-muted-foreground">{t("viewer.assembly.colors")}</span>
          <SegmentedControl
            label={t("viewer.assembly.colors")}
            options={PART_COLOR_MODES}
            labels={{ part: t("viewer.assembly.colorsPart"), printed: t("viewer.assembly.colorsPrinted") }}
            value={state.colorMode}
            onChange={state.setColorMode}
          />
        </div>
      )}
      <ul aria-label={t("viewer.assembly.parts")}>{branch(null, 0)}</ul>
    </div>
  );
}
