/** The rows of an import, to tick: read on as you scroll, only those in view drawn. */
import { useEffect, useRef, useState } from "react";
import { ArrowLeftRightIcon, BanIcon, CheckIcon, PlusIcon } from "lucide-react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { rowsPage, useImportRows, type RowFilter } from "@/api/hardwareImports";
import type { HardwareImport, HardwareImportRow, HardwareImportRowStatus } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";
import { ROW_LINE } from "@/components/ui/row-line";
import { useDebouncedValue } from "@/lib/format";
import { failure } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { isPicked, setRows, setStatuses, setTake, statusesState, TAKEABLE, type Selection } from "./selection";

const STATUSES: HardwareImportRowStatus[] = ["new", "changed", "same", "refused"];
const ICONS = { new: PlusIcon, changed: ArrowLeftRightIcon, same: CheckIcon, refused: BanIcon };
const COLUMNS = "grid grid-cols-[1rem_minmax(0,1fr)_6.5rem] gap-x-3 px-3 @2xl:grid-cols-[1rem_minmax(0,1fr)_8rem_7rem]";
const WIDE = "hidden min-w-0 truncate text-muted-foreground @2xl:block";
const HEADER = 36;

const shown = (value: unknown) =>
  value === null || value === undefined || value === "" ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value);

function useFieldName() {
  const { t } = useTranslation();
  return (name: string) =>
    name.startsWith("file ") ? name : t(`hardwareImport.field.${name}`, { defaultValue: name.replaceAll("_", " ") });
}

type Select = (update: (s: Selection) => Selection) => void;

function Differences({ row, selection, onSelect, name }: { row: HardwareImportRow; selection: Selection; onSelect: Select; name: string }) {
  const { t } = useTranslation();
  const fieldName = useFieldName();
  const entries = Object.entries(row.differences);
  if (!entries.length) return null;
  const blocked = row.blocked ?? {};
  const takable = entries.some(([field]) => !(field in blocked));
  const taken = selection.takeAll ? isPicked(selection, row) : selection.take.has(row.n);
  return (
    <div className="mt-1 text-xs">
      <table className="w-full table-fixed">
        <thead className="text-muted-foreground">
          <tr>
            <th scope="col" className="w-1/4 text-left font-medium">{t("hardwareImport.differs")}</th>
            <th scope="col" className="text-left font-medium">{t("hardwareImport.yours")}</th>
            <th scope="col" className="text-left font-medium">{t("hardwareImport.packs")}</th>
          </tr>
        </thead>
        <tbody>
          {entries.map(([field, [have, pack]]) => (
            <tr key={field} className="align-top break-words">
              <th scope="row" className="pr-2 text-left font-normal">{fieldName(field)}</th>
              <td className="pr-2">{field.startsWith("file ") ? t(have ? "hardwareImport.fileKept" : "hardwareImport.fileNone") : shown(have)}</td>
              <td>
                {field.startsWith("file ") ? t("hardwareImport.fileOther") : shown(pack)}
                {blocked[field] && <span className="block text-muted-foreground">{t("hardwareImport.stays", { why: blocked[field] })}</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {takable && (
        <label className="mt-1 flex items-center gap-2">
          {t("hardwareImport.takePack")}
          <Checkbox
            checked={taken}
            disabled={selection.takeAll}
            title={selection.takeAll ? t("hardwareImport.takeAllOn") : undefined}
            aria-label={t("hardwareImport.takePackOf", { name })}
            onCheckedChange={(v) => onSelect((s) => setTake(s, row, v === true))}
          />
        </label>
      )}
    </div>
  );
}

function Row({ row, selection, onSelect }: { row: HardwareImportRow; selection: Selection; onSelect: Select }) {
  const { t } = useTranslation();
  const fieldName = useFieldName();
  const Icon = ICONS[row.status];
  const refused = row.status === "refused";
  const maker = [row.maker?.brand, row.maker?.part_number].filter(Boolean).join(" ");
  const detail = [
    maker,
    row.quantity != null && t("hardwareImport.quantity", { count: row.quantity }),
    row.files.length > 0 && t("hardwareImport.fileCount", { count: row.files.length }),
  ].filter(Boolean);
  const where = t("hardwareImport.line", { line: row.line, table: row.table });
  const name = row.name || where;
  return (
    <>
      <span role="cell" className="pt-0.5">
        <Checkbox
          checked={isPicked(selection, row)}
          disabled={refused}
          title={refused ? (row.reason ?? undefined) : undefined}
          aria-label={t("hardwareImport.tick", { name })}
          onCheckedChange={(v) => onSelect((s) => setRows(s, [row], v === true))}
        />
      </span>
      <span role="cell" className="min-w-0 break-words">
        {name}
        {detail.length > 0 && <span className="block text-xs text-muted-foreground">{detail.join(" · ")}</span>}
        {row.reason && <span className="block text-xs text-muted-foreground">{refused ? `${where}: ${row.reason}` : row.reason}</span>}
        {row.adds.length > 0 && (
          <span className="block text-xs text-muted-foreground">
            {t("hardwareImport.adds", { what: row.adds.map(fieldName).join(", ") })}
          </span>
        )}
      </span>
      <span role="cell" className={WIDE}>{row.kind}</span>
      <span role="cell" className={cn("flex items-start gap-1 text-xs", refused && "text-destructive")}>
        <Icon aria-hidden className="mt-0.5 size-3 shrink-0" />
        {t(`hardwareImport.status.${row.status}`)}
      </span>
      {/* Under the name and the columns after it: they need the width. */}
      {Object.keys(row.differences).length > 0 && (
        <span role="cell" className="col-start-2 col-end-[-1] min-w-0">
          <Differences row={row} selection={selection} onSelect={onSelect} name={name} />
        </span>
      )}
    </>
  );
}

export function ReviewList({
  row,
  selection,
  onSelect,
  status,
  onStatus,
}: {
  row: HardwareImport;
  selection: Selection;
  onSelect: Select;
  status: HardwareImportRowStatus | undefined;
  onStatus: (status: HardwareImportRowStatus | undefined) => void;
}) {
  const { t } = useTranslation();
  const [kind, setKind] = useState("");
  const [text, setText] = useState("");
  const q = useDebouncedValue(text.trim(), 300);
  const filter: RowFilter = { status, kind: kind || undefined, q: q || undefined };
  const list = useImportRows(row.id, filter);
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const total = list.data?.pages[0]?.total;
  const [ticking, setTicking] = useState(false);

  const scroller = useRef<HTMLDivElement>(null);
  // oxlint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual returns unmemoizable functions; nothing here is memoized on it
  const virtualizer = useVirtualizer({
    count: items.length,
    getScrollElement: () => scroller.current,
    estimateSize: () => 56,
    getItemKey: (i) => items[i].n,
    scrollMargin: HEADER,
    overscan: 10,
    initialRect: { width: 800, height: 600 },
  });
  const visible = virtualizer.getVirtualItems();
  const last = visible.at(-1)?.index ?? 0;
  const { hasNextPage, isFetchingNextPage, isError, fetchNextPage } = list;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage && !isError && last >= items.length - 40) void fetchNextPage();
  }, [last, items.length, hasNextPage, isFetchingNextPage, isError, fetchNextPage]);
  useEffect(() => {
    if (scroller.current) scroller.current.scrollTop = 0;
  }, [status, kind, q]);

  const statuses = status ? TAKEABLE.filter((s) => s === status) : TAKEABLE;
  // By status alone the counts say how many are ticked; by kind or words, the rows read.
  const narrowed = Boolean(kind || q);
  const pickable = items.filter((r) => r.status !== "refused");
  const ticked = pickable.filter((r) => isPicked(selection, r)).length;
  const headState = !narrowed
    ? statusesState(selection, statuses, row.counts)
    : !ticked
      ? false
      : ticked === pickable.length && !hasNextPage
        ? true
        : "indeterminate";

  const tickShown = async (value: boolean) => {
    if (!narrowed) return onSelect((s) => setStatuses(s, statuses, value));
    setTicking(true);
    try {
      const rows: HardwareImportRow[] = [];
      for (let cursor: number | null = 0; cursor !== null; ) {
        const page = await rowsPage(row.id, filter, cursor, 500);
        rows.push(...page.items);
        cursor = page.next_cursor;
      }
      onSelect((s) => setRows(s, rows, value));
    } catch (error) {
      toast.error(failure(error, t("hardwareImport.loadFailed")));
    } finally {
      setTicking(false);
    }
  };

  const sum = STATUSES.reduce((n, s) => n + row.counts[s], 0);
  return (
    <div className="@container flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto">
      <div role="group" aria-label={t("hardwareImport.show")} className="flex shrink-0 flex-wrap gap-1">
        {[undefined, ...STATUSES].map((s) => (
          <Button
            key={s ?? "all"}
            type="button"
            size="sm"
            variant="outline"
            aria-pressed={status === s}
            className="aria-pressed:border-primary aria-pressed:bg-primary/15 aria-pressed:ring-1 aria-pressed:ring-primary aria-pressed:ring-inset"
            onClick={() => onStatus(s)}
          >
            {t(`hardwareImport.status.${s ?? "all"}`)} <span className="tabular-nums">{s ? row.counts[s] : sum}</span>
          </Button>
        ))}
      </div>
      <div className="flex shrink-0 flex-col gap-2 @md:flex-row @md:flex-wrap @md:items-center @md:gap-x-4">
        <div className="flex items-center gap-2">
          <Label htmlFor="import-kind" className="w-12 shrink-0 @md:w-auto">{t("hardwareImport.kind")}</Label>
          <select id="import-kind" className={cn(nativeSelectClass, "w-full min-w-0 @md:w-48")} value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="">{t("hardwarePage.anyKind")}</option>
            {Object.entries(row.kinds).map(([k, n]) => (
              <option key={k} value={k}>{`${k} (${n})`}</option>
            ))}
          </select>
        </div>
        <div className="flex items-center gap-2">
          <Label htmlFor="import-search" className="w-12 shrink-0 @md:w-auto">{t("hardwarePage.search")}</Label>
          <Input id="import-search" className="w-full min-w-0 @md:w-48" maxLength={200} value={text} onChange={(e) => setText(e.target.value)} />
        </div>
        {row.counts.changed > 0 && (
          <label className="flex items-center gap-2 text-sm">
            {t("hardwareImport.takeAll")}
            <Checkbox checked={selection.takeAll} onCheckedChange={(v) => onSelect((s) => ({ ...s, takeAll: v === true }))} />
          </label>
        )}
      </div>
      <div ref={scroller} role="table" aria-label={t("hardwareImport.parts")} aria-rowcount={total} className="min-h-64 flex-1 overflow-y-auto rounded-lg border border-border bg-card">
        <div role="row" className={cn(COLUMNS, "sticky top-0 z-10 h-9 items-center border-b border-border bg-card text-xs font-medium text-muted-foreground")}>
          <span role="columnheader">
            <Checkbox
              checked={headState}
              disabled={ticking || !statuses.length || !total}
              title={!statuses.length ? t("hardwareImport.refusedNoTick") : undefined}
              aria-label={t("hardwareImport.allShown")}
              onCheckedChange={() => void tickShown(headState !== true)}
            />
          </span>
          <span role="columnheader">{t(ticking ? "hardwareImport.ticking" : "hardwarePage.field.part")}</span>
          <span role="columnheader" className={WIDE}>{t("hardwareImport.kind")}</span>
          <span role="columnheader">{t("hardwareImport.statusLabel")}</span>
        </div>
        {list.isError && !items.length ? (
          <p role="alert" className="p-4 text-destructive">{failure(list.error, t("hardwareImport.loadFailed"))}</p>
        ) : total === 0 ? (
          <p className="p-4 text-center text-muted-foreground">{t("hardwarePage.noMatch")}</p>
        ) : (
          <div className="relative" style={{ height: virtualizer.getTotalSize() }}>
            {visible.map((v) => (
              <div
                key={v.key}
                ref={virtualizer.measureElement}
                data-index={v.index}
                role="row"
                aria-rowindex={v.index + 1}
                className={cn(COLUMNS, ROW_LINE, "absolute inset-x-0 top-0 items-start py-2")}
                style={{ transform: `translateY(${v.start - HEADER}px)` }}
              >
                <Row row={items[v.index]} selection={selection} onSelect={onSelect} />
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
