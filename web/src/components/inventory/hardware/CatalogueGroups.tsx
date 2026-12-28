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
import { groupState, partTicked, toggleGroup, togglePart, type Selection } from "./catalogueSelection";
import { Heading, LoadMore } from "./shared";

/** Heading, group lines and rows share it. */
const COLUMNS =
  "grid grid-cols-[1rem_minmax(0,1fr)_5rem] items-center gap-x-2 px-3 @3xl:grid-cols-[1rem_minmax(0,1fr)_8rem_12rem_5rem_5rem]";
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
  return (g: HardwareGroup) => {
    const named = SIZE_NAMES[g.category];
    const size = g.size && named ? t(`hardwarePage.${named}`, { size: g.size }) : g.size;
    const variant = g.variant && t(`guideEditor.option.${g.variant}`, g.variant);
    const rest = [variant, size].filter(Boolean);
    return [g.kind ?? t(`guideEditor.option.${g.category}`), ...(rest.length ? rest : [t("hardwarePage.groupOther")])].join(" · ");
  };
}

interface Actions {
  match: HardwareExportMatch;
  selection: Selection;
  onSelection: (change: (old: Selection) => Selection) => void;
  onOpen: (hardware: HardwareOut, from: HTMLElement) => void;
  onStock?: (hardware: HardwareOut) => void;
}

/** A click on a row, but not on what has a job of its own. */
const onRow = (event: React.MouseEvent) =>
  event.currentTarget.contains(event.target as Node) && !(event.target as Element).closest("button, a, input, label, [role=checkbox]");

function Parts({ group, match, selection, onSelection, onOpen, onStock }: Actions & { group: HardwareGroup }) {
  const { t } = useTranslation();
  const list = useHardwareGroupParts(match, group);
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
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
          className={cn(COLUMNS, ROW_LINE, "min-h-12 cursor-pointer py-1.5 hover:bg-foreground/5")}
          onClick={(e) => {
            const name = e.currentTarget.querySelector<HTMLElement>("[data-name]");
            if (onRow(e) && name) onOpen(hw, name);
          }}
        >
          <span role="cell">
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
          <span role="cell" className={cn(WIDE, "text-right tabular-nums")}>{hw.mine || ""}</span>
          <span role="cell">
            {onStock && (
              <Button type="button" variant="outline" size="sm" className="w-full" aria-label={t("hardwarePage.stockNamed", { name: hw.name })} onClick={() => onStock(hw)}>
                {t("common.add")}
              </Button>
            )}
          </span>
        </div>
      ))}
      <LoadMore more={list.hasNextPage} loading={list.isFetching} failed={list.isError} onMore={() => void list.fetchNextPage()} />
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
      <div role="table" aria-label={t("hardwarePage.tab.catalogue")} className="overflow-hidden rounded-xl border border-border bg-card">
        <Heading className={COLUMNS}>
          <span role="columnheader" aria-label={t("hardwareImport.export.tickColumn")} />
          <span role="columnheader">{t("hardwarePage.field.part")}</span>
          <span role="columnheader" className={WIDE}>{t("hardwarePage.field.standard")}</span>
          <span role="columnheader" className={WIDE}>{t("hardwarePage.makers")}</span>
          <span role="columnheader" className={cn(WIDE, "text-right")}>{t("hardwarePage.field.mine")}</span>
          <span role="columnheader" />
        </Heading>
        {groups.map((group) => {
          const name = nameOf(group);
          const open = isOpen(group);
          return (
            <div role="rowgroup" key={`${group.category}:${group.kind}:${group.key}`}>
              <div
                role="row"
                className={cn(COLUMNS, ROW_LINE, "min-h-10 cursor-pointer py-1 font-medium hover:bg-foreground/5")}
                onClick={(e) => onRow(e) && onToggle(group)}
              >
                <span role="cell">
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
                    <span className="min-w-0 break-words">{name}</span>
                  </button>
                </span>
                <span role="cell" className="text-center text-muted-foreground tabular-nums">{group.count}</span>
              </div>
              {open && <Parts group={group} {...actions} />}
            </div>
          );
        })}
      </div>
    </div>
  );
}
