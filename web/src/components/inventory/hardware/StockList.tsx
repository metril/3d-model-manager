/** Stock, one line per part with its total, opened to a line per maker. */
import { ROW_LINE } from "@/components/ui/row-line";
import { useRef, useState, type MouseEvent, type ReactNode } from "react";
import { ChevronRightIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { groupKey, useExportStock, useHardwareStock } from "@/api/hardwareStock";
import { useLocations } from "@/api/spoolAdmin";
import type { HardwareCategory, HardwareStockOut, HardwareStockPart } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { formatCost, formatDateTime, useDebouncedValue } from "@/lib/format";
import { failure, makerName, sizeName } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { CategoryFilter, SearchFilter } from "./filters";
import { Amount, Heading, LoadMore } from "./shared";
import { StockSheet } from "./StockSheet";

/** One template for the heading and every row, so the columns line up. */
const columns = (all: boolean) =>
  cn(
    "grid grid-cols-[2rem_minmax(0,1fr)] items-center gap-x-2 px-2 @lg:grid-cols-[2rem_minmax(0,1fr)_12rem]",
    all
      ? "@4xl:grid-cols-[2rem_minmax(0,1fr)_12rem_4rem_7rem_11rem_7rem]"
      : "@4xl:grid-cols-[2rem_minmax(0,1fr)_12rem_5rem_9rem_11rem]",
  );
const WIDE = "hidden min-w-0 truncate pl-2 text-sm text-muted-foreground @4xl:block";
/** Under the name while the amount has no column of its own. */
const AMOUNT = "col-start-2 @lg:col-start-auto flex justify-start @lg:justify-end";

/** A number where the amount fields of other rows have theirs. */
function Count({ value }: { value: number }) {
  return (
    <span className="flex items-center gap-1">
      <span aria-hidden className="w-8" />
      <span className="w-[110px] px-2.5 text-right tabular-nums">{value}</span>
      <span aria-hidden className="w-8" />
    </span>
  );
}

function Cells({ part, owner, all }: { part: HardwareStockPart | null; owner: string; all: boolean }) {
  return (
    <>
      <span className={cn(WIDE, "text-right tabular-nums")}>{part && part.unit_cost !== null ? formatCost(part.unit_cost) : ""}</span>
      <span className={WIDE}>{part?.location?.name}</span>
      <span className={WIDE}>{part ? formatDateTime(part.updated_at) : ""}</span>
      {all && <span className={WIDE}>{owner}</span>}
    </>
  );
}

/** What the columns say, where there is no room for them. */
function Narrow({ items }: { items: (string | false | null | undefined)[] }) {
  const text = items.filter(Boolean).join(" · ");
  return text ? <span className="block text-xs break-words text-muted-foreground @4xl:hidden">{text}</span> : null;
}

function Name({ children, onOpen, indent }: { children: ReactNode; onOpen: (event: MouseEvent<HTMLElement>) => void; indent: boolean }) {
  return (
    <span className={cn("block min-w-0", indent && "pl-4")}>
      <button type="button" className="block w-full rounded-sm text-left hover:underline focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none" onClick={onOpen}>
        {children}
      </button>
    </span>
  );
}

function Entry({ row, all, indent, onOpen }: { row: HardwareStockOut; all: boolean; indent: boolean; onOpen: (event: MouseEvent<HTMLElement>) => void }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const single = row.parts.length === 1 ? row.parts[0]! : null;
  const sub = (part: HardwareStockPart | null) => [
    part && part.unit_cost !== null && formatCost(part.unit_cost),
    part?.location?.name,
    all && row.owner.name,
  ];
  const amount = (part: HardwareStockPart) =>
    row.can_edit ? <Amount part={part} name={row.hardware.name} /> : <Count value={part.quantity} />;
  return (
    <>
      <div role="row" className={cn(columns(all), ROW_LINE, "min-h-12 py-1.5")}>
        <span role="cell">
          {!single && (
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-expanded={open}
              aria-label={t("hardwarePage.makersOf", { name: row.hardware.name })}
              onClick={() => setOpen(!open)}
            >
              <ChevronRightIcon className={cn(open && "rotate-90")} />
            </Button>
          )}
        </span>
        <span role="cell" className="min-w-0">
          <Name indent={indent} onOpen={onOpen}>
            <span className="block break-words">{row.hardware.name}</span>
            <span className="block text-xs break-words text-muted-foreground">
              {single
                ? makerName(t, single.source)
                : row.parts.map((p) => `${makerName(t, p.source)} ${p.quantity}`).join(" · ")}
            </span>
          </Name>
          <span className={cn("block", indent && "pl-4")}>
            <Narrow items={sub(single)} />
          </span>
        </span>
        <span role="cell" className={AMOUNT}>
          {single ? amount(single) : <Count value={row.total} />}
        </span>
        <Cells part={single} owner={row.owner.name} all={all} />
      </div>
      {open &&
        !single &&
        row.parts.map((part) => (
          <div role="row" key={part.id} className={cn(columns(all), ROW_LINE, "min-h-11 py-1 bg-muted/40")}>
            <span role="cell" />
            <span role="cell" className={cn("min-w-0 break-words pl-4", indent && "pl-8")}>
              {makerName(t, part.source)}
              <Narrow items={sub(part)} />
            </span>
            <span role="cell" className={AMOUNT}>
              {amount(part)}
            </span>
            <Cells part={part} owner={row.owner.name} all={all} />
          </div>
        ))}
    </>
  );
}

/** Rows of one person's size together, where their first one is. */
function bySize(rows: HardwareStockOut[]) {
  const groups = new Map<string, HardwareStockOut[]>();
  for (const row of rows) {
    const key = `${row.owner.id}:${row.base_key}`;
    const group = groups.get(key);
    if (group) group.push(row);
    else groups.set(key, [row]);
  }
  return [...groups];
}

export function StockList({ all }: { all: boolean }) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  const [category, setCategory] = useState<HardwareCategory>();
  const [locationId, setLocationId] = useState<number>();
  const [grouped, setGrouped] = useState(false);
  const [openKey, setOpenKey] = useState<string | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const q = useDebouncedValue(text.trim(), 300);
  const locations = useLocations();
  const exportCsv = useExportStock();
  const stock = useHardwareStock({ owner: all ? "all" : "me", q, category, locationId });
  const rows = stock.data?.pages.flatMap((p) => p.items) ?? [];
  const total = stock.data?.pages[0]?.total;
  const opened = rows.find((r) => groupKey(r) === openKey) ?? null;
  const entry = (row: HardwareStockOut, indent: boolean) => (
    <Entry key={groupKey(row)} row={row} all={all} indent={indent} onOpen={(e) => {
      opener.current = e.currentTarget;
      setOpenKey(groupKey(row));
    }} />
  );

  return (
    <div className="@container flex flex-col gap-3">
      <div className="flex flex-wrap items-end gap-3">
        <SearchFilter value={text} onChange={setText} />
        <CategoryFilter value={category} onChange={setCategory} />
        <div className="flex w-full flex-col gap-1.5 @md:w-40">
          <Label htmlFor="stock-location">{t("hardwarePage.field.location")}</Label>
          <select
            id="stock-location"
            className={cn(nativeSelectClass, "w-full")}
            value={locationId ?? ""}
            onChange={(e) => setLocationId(e.target.value ? Number(e.target.value) : undefined)}
          >
            <option value="">{t("hardwarePage.anyPlace")}</option>
            {(locations.data ?? []).map((l) => (
              <option key={l.id} value={l.id}>
                {l.name}
              </option>
            ))}
          </select>
        </div>
        <div className="flex h-8 items-center gap-2">
          <Label htmlFor="stock-group">{t("hardwarePage.groupBySize")}</Label>
          <Switch id="stock-group" checked={grouped} onCheckedChange={setGrouped} />
        </div>
        {!all && (
          <Button type="button" variant="outline" className="ml-auto" disabled={exportCsv.isPending} onClick={() => exportCsv.mutate(undefined, { onError: (e) => toast.error(failure(e, t("hardwarePage.saveFailed"))) })}>
            {t("hardwarePage.exportCsv")}
          </Button>
        )}
      </div>

      <p role="status" className="h-5 text-sm text-muted-foreground">
        {total === undefined ? "" : t("hardwarePage.parts", { count: total })}
      </p>

      {stock.isLoading ? (
        <Skeleton className="h-32 w-full rounded-lg" />
      ) : stock.isError && !rows.length ? (
        <p role="alert" className="text-destructive">
          {failure(stock.error, t("hardwarePage.loadFailed"))}
        </p>
      ) : !rows.length ? (
        <p className="py-4 text-center text-muted-foreground">
          {t(q || category || locationId ? "hardwarePage.noMatch" : "hardwarePage.empty")}
        </p>
      ) : (
        <div role="table" aria-label={t("hardwarePage.title")} className="overflow-hidden rounded-xl border border-border bg-card">
          <Heading className={columns(all)}>
            <span role="columnheader" />
            <span role="columnheader">{t("hardwarePage.field.part")}</span>
            <span role="columnheader" className="hidden justify-end @lg:flex">
              <span className="w-[110px] px-2.5 text-right">{t("hardwarePage.field.amount")}</span>
              <span className="w-9" />
            </span>
            <span role="columnheader" className={cn(WIDE, "text-right")}>{t("hardwarePage.field.price")}</span>
            <span role="columnheader" className={WIDE}>{t("hardwarePage.field.location")}</span>
            <span role="columnheader" className={WIDE}>{t("hardwarePage.field.updated")}</span>
            {all && <span role="columnheader" className={WIDE}>{t("hardwarePage.field.owner")}</span>}
          </Heading>
          <div>
            {grouped
              ? bySize(rows).map(([key, group]) =>
                  group.length === 1 ? (
                    entry(group[0]!, false)
                  ) : (
                    <div key={key} className="border-b border-border last:border-b-0">
                      <div role="row" className={cn(columns(all), ROW_LINE, "min-h-12 bg-muted py-1.5 font-medium")}>
                        <span role="cell" />
                        <span role="cell" className="min-w-0 break-words">
                          {sizeName(group[0]!.hardware)}
                          <Narrow items={[all && group[0]!.owner.name]} />
                        </span>
                        <span role="cell" className={AMOUNT}>
                          <Count value={group[0]!.size_total} />
                        </span>
                        <Cells part={null} owner={group[0]!.owner.name} all={all} />
                      </div>
                      {group.map((row) => entry(row, true))}
                    </div>
                  ),
                )
              : rows.map((row) => entry(row, false))}
          </div>
        </div>
      )}
      {stock.isError && rows.length > 0 && (
        <p role="alert" className="text-destructive">
          {failure(stock.error, t("hardwarePage.loadFailed"))}
        </p>
      )}
      <LoadMore more={stock.hasNextPage} loading={stock.isFetching} failed={stock.isError} onMore={() => void stock.fetchNextPage()} />
      <StockSheet opener={opener} row={opened} onClose={() => setOpenKey(null)} />
    </div>
  );
}
