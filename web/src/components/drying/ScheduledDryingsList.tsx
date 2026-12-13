/** Upcoming/running drying schedules, across printers or for one printer (compact, inside the dialog). */
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import { useAllDryingSchedules, useCancelSchedule, useDryingSchedules } from "@/api/drying";
import { usePrinters } from "@/api/printers";
import type { ScheduledDrying } from "@/api/types";
import { unitLabel } from "@/components/print/card/ams";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EMPTY_VALUE } from "@/lib/format";
import { cn } from "@/lib/utils";

const LIVE = new Set(["pending", "waiting", "running", "failed"]);

// Wide: [printer] | unit | filament | start | state | source | note | cancel. Narrow: two columns, same cells.
const GRID_PRINTER =
  "grid-cols-2 @3xl:grid-cols-[8rem_4.5rem_11rem_12rem_6rem_8rem_minmax(0,1fr)_4.5rem]";
const GRID_SINGLE = "grid-cols-2 @3xl:grid-cols-[4.5rem_11rem_12rem_6rem_8rem_minmax(0,1fr)_4.5rem]";

function Row({ s, printerName, showPrinter }: { s: ScheduledDrying; printerName: string; showPrinter: boolean }) {
  const { t } = useTranslation();
  const { canPrinter } = useAuth();
  const cancel = useCancelSchedule();
  const when = s.start_after ? new Date(s.start_after).toLocaleString() : t("drying.asap");
  const reason = s.status === "waiting" && s.waiting_reason ? t(`drying.waiting.${s.waiting_reason}`, { defaultValue: s.waiting_reason }) : null;
  const failure =
    s.status === "failed" && s.error_code
      ? t(`drying.waiting.${s.error_code}`, { defaultValue: t(`drying.failure.${s.error_code}`, { defaultValue: s.error_code }) })
      : null;
  return (
    <li className={cn("grid items-center gap-x-2 gap-y-1 text-sm", showPrinter ? GRID_PRINTER : GRID_SINGLE)} data-testid="dry-schedule">
      {showPrinter ? <span className="min-w-0 truncate font-medium" title={printerName}>{printerName}</span> : null}
      <span>{unitLabel(s.ams_id)}</span>
      <span className="min-w-0 truncate tabular-nums">
        {s.filament} · {s.temp}°C · {s.duration_hours}h
      </span>
      <span className="min-w-0 text-muted-foreground tabular-nums @3xl:truncate" title={when}>{when}</span>
      <span>
        <Badge variant="secondary">{t(`drying.state.${s.status}`)}</Badge>
      </span>
      <span>{s.source !== "manual" ? <Badge variant="outline">{t(`drying.list.source.${s.source}`)}</Badge> : <span className="text-muted-foreground">{EMPTY_VALUE}</span>}</span>
      <span className={cn("col-span-full min-w-0 truncate text-xs @3xl:col-span-1", !reason && !failure && "hidden @3xl:block")}>
        {reason ? <span className="text-muted-foreground">{reason}</span> : null}
        {failure ? <span className="text-destructive">{failure}</span> : null}
      </span>
      <span className="col-start-2 justify-self-end @3xl:col-auto">
        {(s.status === "pending" || s.status === "waiting") && canPrinter(s.printer_id, "control") ? (
          <Button type="button" size="xs" variant="ghost" disabled={cancel.isPending} onClick={() => cancel.mutate(s)}>
            {t("drying.cancel")}
          </Button>
        ) : null}
      </span>
    </li>
  );
}

export function ScheduledDryingsList({ printerId, amsId, compact }: { printerId?: number; amsId?: number; compact?: boolean }) {
  const { t } = useTranslation();
  const printers = usePrinters();
  const one = useDryingSchedules(printerId ?? 0, printerId != null);
  const all = useAllDryingSchedules(printerId != null ? [] : (printers.data ?? []).map((p) => p.id));
  const rows = (printerId != null ? (one.data ?? []) : all.data)
    .filter((s) => LIVE.has(s.status) && (amsId == null || s.ams_id === amsId))
    .sort((a, b) => (a.start_after ?? "").localeCompare(b.start_after ?? ""));
  const name = (id: number) => printers.data?.find((p) => p.id === id)?.name ?? `#${id}`;
  const body =
    rows.length === 0 ? (
      <p className="text-sm text-muted-foreground">{t("drying.noSchedules")}</p>
    ) : (
      <ul className="@container space-y-1.5">
        {rows.map((s) => (
          <Row key={s.id} s={s} printerName={name(s.printer_id)} showPrinter={printerId == null} />
        ))}
      </ul>
    );
  if (compact) return body;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("drying.list.title")}</CardTitle>
        <CardDescription>{t("drying.list.description")}</CardDescription>
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  );
}
