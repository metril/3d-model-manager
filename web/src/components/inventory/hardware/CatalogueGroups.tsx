/** One line per group; opening it loads its parts, shortest first. */
import { ChevronRightIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useHardwareGroupParts } from "@/api/hardware";
import type { HardwareExportMatch, HardwareGroup, HardwareOut } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ROW_LINE } from "@/components/ui/row-line";
import { Skeleton } from "@/components/ui/skeleton";
import { brands, failure } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { groupId, groupState, partTicked, toggleGroup, togglePart, type Selection } from "./catalogueSelection";
import { Heading, LoadMore } from "./shared";

/** Heading, group lines and rows share it. */
const COLUMNS =
  "grid grid-cols-[1rem_minmax(0,1fr)_4rem] items-center gap-x-2 px-2 @md:grid-cols-[1rem_minmax(0,1fr)_6rem] @md:px-3 @3xl:grid-cols-[1rem_minmax(0,1fr)_7rem_9rem_5rem_6rem]";
const WIDE = "hidden min-w-0 truncate text-muted-foreground @3xl:block";

const SIZE_NAMES: Partial<Record<HardwareGroup["category"], "bore" | "diameter" | "innerDiameter" | "outerDiameter">> = {
  bearing: "bore",
  pin: "diameter",
  rivet: "diameter",
  o_ring: "innerDiameter",
  spacer: "innerDiameter",
  spring: "outerDiameter",
};

function useGroupName() {
  const { t } = useTranslation();
  return (g: HardwareGroup, withKind = true) => {
    const named = SIZE_NAMES[g.category];
    const size = g.size && named ? t(`hardwarePage.${named}`, { size: g.size }) : g.size;
    const variant = g.variant && t(`guideEditor.option.${g.variant}`, g.variant);
    const rest = [variant, size].filter(Boolean);
    const kind = withKind ? [g.kind ?? t(`guideEditor.option.${g.category}`)] : [];
    return [...kind, ...(rest.length ? rest : [t("hardwarePage.groupOther")])].join(" · ");
  };
}

interface Actions {
  match: HardwareExportMatch;
  selection: Selection;
  onSelection: (change: (old: Selection) => Selection) => void;
  onOpen: (hardware: HardwareOut, from: HTMLElement) => void;
  onStock?: (hardware: HardwareOut) => void;
  /** Everything matched, fetched once: groups that name their parts take them from it. */
  whole?: { items: HardwareOut[] | undefined; isError: boolean; error: unknown };
}

/** A click on a row, but not on what has a job of its own. */
const onRow = (event: React.MouseEvent) =>
  event.currentTarget.contains(event.target as Node) && !(event.target as Element).closest("button, a, input, label, [role=checkbox]");

function Parts({ group, match, selection, onSelection, onOpen, onStock, whole }: Actions & { group: HardwareGroup }) {
  const { t } = useTranslation();
  const ids = whole && group.ids ? new Set(group.ids) : null;
  const own = useHardwareGroupParts(match, group, !ids);
  const list = ids ? { isLoading: !whole!.items && !whole!.isError, isError: whole!.isError, error: whole!.error } : own;
  const items = ids ? (whole!.items?.filter((hw) => ids.has(hw.id)) ?? []) : (own.data?.pages.flatMap((p) => p.items) ?? []);
  if (list.isLoading) return <Skeleton className="mx-3 my-2 h-8 rounded-lg" />;
  if (list.isError && !items.length)
    return (
      <p role="alert" className="px-3 py-2 text-destructive">
        {failure(list.error, t("hardwarePage.loadFailed"))}
      </p>
    );
  return (
    <>
      {items.map((hw) => (
        <div
          role="row"
          key={hw.id}
          // Set in under its group.
          className={cn(COLUMNS, ROW_LINE, "min-h-11 cursor-pointer py-1.5 pl-7.5 last:border-b hover:bg-foreground/5 @md:pl-8.5")}
          onClick={(e) => {
            const name = e.currentTarget.querySelector<HTMLElement>("[data-name]");
            if (onRow(e) && name) onOpen(hw, name);
          }}
        >
          <span role="cell" className="flex">
            <Checkbox
              checked={partTicked(selection, hw.id, group, match)}
              aria-label={t("hardwareImport.export.tickNamed", { name: hw.name })}
              onCheckedChange={() => onSelection((old) => togglePart(old, hw.id, group, match))}
            />
          </span>
          <span role="cell" className="min-w-0">
            <button
              type="button"
              data-name
              className="block w-full rounded-sm text-left break-words focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none"
              onClick={(e) => onOpen(hw, e.currentTarget)}
            >
              {hw.name}
            </button>
            <span className="block text-xs break-words text-muted-foreground @3xl:hidden">
              {[hw.standard, brands(hw), (hw.mine ?? 0) > 0 && t("hardwarePage.mine", { count: hw.mine })].filter(Boolean).join(" · ")}
            </span>
          </span>
          <span role="cell" className={WIDE}>{hw.standard}</span>
          <span role="cell" className={WIDE} title={brands(hw)}>{brands(hw)}</span>
          <span role="cell" className={cn(WIDE, "tabular-nums")}>{hw.mine || ""}</span>
          <span role="cell" className="flex">
            {onStock && (
              <Button type="button" variant="outline" size="sm" className="w-full" aria-label={t("hardwarePage.stockNamed", { name: hw.name })} onClick={() => onStock(hw)}>
                <span className="@md:hidden">{t("common.add")}</span>
                <span className="hidden @md:inline">{t("hardwarePage.addStock")}</span>
              </Button>
            )}
          </span>
        </div>
      ))}
      {!ids && <LoadMore more={own.hasNextPage} loading={own.isFetching} failed={own.isError} onMore={() => void own.fetchNextPage()} />}
    </>
  );
}

export function CatalogueGroups({
  groups,
  isOpen,
  onToggle,
  ...actions
}: Actions & {
  groups: HardwareGroup[];
  isOpen: (group: HardwareGroup) => boolean;
  onToggle: (group: HardwareGroup) => void;
}) {
  const { t } = useTranslation();
  const nameOf = useGroupName();
  const { match, selection, onSelection } = actions;
  return (
    <div className="@container min-w-0">
      <div role="table" aria-label={t("hardwarePage.tab.catalogue")} className="overflow-hidden rounded-b-xl border border-t-0 border-border bg-card text-sm">
        <Heading className={COLUMNS}>
          <span role="columnheader" aria-label={t("hardwareImport.export.tickColumn")} />
          <span role="columnheader" className="pl-5.5">{t("hardwarePage.field.part")}</span>
          <span role="columnheader" className={WIDE}>{t("hardwarePage.field.standard")}</span>
          <span role="columnheader" className={WIDE}>{t("hardwarePage.makers")}</span>
          <span role="columnheader" className={WIDE}>{t("hardwarePage.stockFilter")}</span>
          <span role="columnheader" />
        </Heading>
        {groups.map((group) => {
          const name = nameOf(group);
          // Where one kind is chosen, saying it on every line only takes room.
          const shown = match.kind || (match.category && match.category !== "custom") ? nameOf(group, false) : name;
          const open = isOpen(group);
          return (
            <div role="rowgroup" key={groupId(group)} className="[&:last-child>*:last-child]:border-b-0">
              <div
                role="row"
                className={cn(COLUMNS, ROW_LINE, "min-h-10 cursor-pointer py-1 font-medium last:border-b hover:bg-foreground/5")}
                onClick={(e) => onRow(e) && onToggle(group)}
              >
                <span role="cell" className="flex">
                  <Checkbox
                    checked={groupState(selection, group, match)}
                    aria-label={t("hardwareImport.export.tickGroup", { name })}
                    onCheckedChange={() => onSelection((old) => toggleGroup(old, group, match))}
                  />
                </span>
                <span role="cell" className="min-w-0 @3xl:col-span-4">
                  <button
                    type="button"
                    aria-expanded={open}
                    className="flex w-full items-center gap-1.5 rounded-sm text-left focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none"
                    onClick={() => onToggle(group)}
                  >
                    <ChevronRightIcon className={cn("size-4 shrink-0", open && "rotate-90")} />
                    <span className="min-w-0 break-words">{shown}</span>
                  </button>
                </span>
                <span role="cell" className="text-xs font-normal whitespace-nowrap text-muted-foreground tabular-nums">
                  {t("hardwarePage.parts", { count: group.count })}
                </span>
              </div>
              {open && <Parts group={group} {...actions} />}
            </div>
          );
        })}
      </div>
    </div>
  );
}
