/** What an undo took back, and what it had to leave and why. */
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";

import { useImportRows } from "@/api/hardwareImports";
import type { HardwareImport, HardwareImportRow, HardwareUndoCounts } from "@/api/types";
import { ROW_LINE } from "@/components/ui/row-line";
import { failure } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { LoadMore } from "../shared";

/** An entry and its maker are one part and one line. Where both stayed, the
 * maker's reason is the cause: the entry stays along with it. */
function onePerPart(rows: HardwareImportRow[]) {
  const parts = new Map<number, { name: string; entry: Set<string>; maker: Set<string> }>();
  for (const row of rows)
    for (const { hardware_id, name, what, why } of row.kept) {
      const part = parts.get(hardware_id) ?? { name: name || row.name, entry: new Set<string>(), maker: new Set<string>() };
      parts.set(hardware_id, part);
      part[what].add(why);
    }
  return [...parts].map(([id, { name, entry, maker }]) => ({
    id,
    name,
    what: maker.size ? (entry.size ? "both" : "maker") : "entry",
    why: [...(maker.size ? maker : entry)].join("; "),
  }));
}

function Kept({ id }: { id: number }) {
  const { t } = useTranslation();
  const query = useImportRows(id, { kept: true });
  const rows = query.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <>
      {query.isError && <p role="alert" className="text-destructive">{failure(query.error, t("hardwareImport.loadFailed"))}</p>}
      <ul aria-label={t("hardwareImport.kept")} className="shrink-0 rounded-lg border border-border bg-card">
        {onePerPart(rows).map(({ id, name, what, why }) => (
          <li key={id} className={cn("px-3 py-1.5 break-words", ROW_LINE)}>
            {/* A new tab: this dialog and its place stay. */}
            <Link to="/inventory/hardware" search={{ tab: "catalogue", part: id }} target="_blank" className="underline underline-offset-2">
              {name}
            </Link>
            <span className="block text-xs text-muted-foreground">
              {what === "both" ? t("hardwareImport.partAndMaker") : t(`hardwareImport.keptWhat.${what}`)}: {why}
            </span>
          </li>
        ))}
      </ul>
      <LoadMore more={query.hasNextPage} loading={query.isFetching} failed={query.isError} onMore={() => void query.fetchNextPage()} />
    </>
  );
}

export function UndoReport({ id, undo }: { id: number; undo: NonNullable<HardwareImport["undo"]> }) {
  const { t } = useTranslation();
  const said = ({ entries, makers, stock }: HardwareUndoCounts) =>
    [
      entries > 0 && t("hardwarePage.parts", { count: entries }),
      makers > 0 && t("hardwareImport.makersN", { count: makers }),
      stock > 0 && t("hardwareImport.stockN", { count: stock }),
    ]
      .filter(Boolean)
      .join(", ");
  const removed = said(undo.removed);
  const kept = said(undo.kept);
  return (
    <>
      {removed && <p>{t("hardwareImport.removed", { what: removed })}</p>}
      {kept && <p>{t("hardwareImport.stayed", { what: kept })}</p>}
      {undo.kept.stock > 0 && <p className="text-sm text-muted-foreground">{t("hardwareImport.stockStays")}</p>}
      {undo.kept.entries + undo.kept.makers > 0 && <Kept id={id} />}
    </>
  );
}
