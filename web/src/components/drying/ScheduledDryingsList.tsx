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

// Wide: [printer] | unit | filament | start | state | source | cancel, the note on its own line below.
// Narrow: two columns of the same cells. Each template fits its breakpoint: 51rem / 43.5rem of tracks and gaps.
const LAYOUT = {
  printer: {
    grid: "grid-cols-2 @min-[52rem]:grid-cols-[7rem_4.5rem_9rem_9.5rem_6rem_7.5rem_4.5rem]",
    cancel: "col-start-2 @min-[52rem]:col-auto",
    when: "@min-[52rem]:truncate",
  },
  single: {
    grid: "grid-cols-2 @min-[44rem]:grid-cols-[4.5rem_9rem_9.5rem_6rem_7.5rem_4.5rem]",
    cancel: "col-start-2 @min-[44rem]:col-auto",
    when: "@min-[44rem]:truncate",
  },
};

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
  const L = showPrinter ? LAYOUT.printer : LAYOUT.single;
  return (
    <li className={cn("grid items-center gap-x-2 gap-y-1 text-sm", L.grid)} data-testid="dry-schedule">
      {showPrinter ? <span className="min-w-0 truncate font-medium" title={printerName}>{printerName}</span> : null}
      <span>{unitLabel(s.ams_id)}</span>
      <span className="min-w-0 truncate tabular-nums">
        {s.filament} · {s.temp}°C · {s.duration_hours}h
      </span>
      <span className={cn("min-w-0 text-muted-foreground tabular-nums", L.when)} title={when}>{when}</span>
      <span>
        <Badge variant="secondary">{t(`drying.state.${s.status}`)}</Badge>
      </span>
      <span>{s.source !== "manual" ? <Badge variant="outline">{t(`drying.list.source.${s.source}`)}</Badge> : <span className="text-muted-foreground">{EMPTY_VALUE}</span>}</span>
      <span className={cn("justify-self-end", L.cancel)}>
        {(s.status === "pending" || s.status === "waiting") && canPrinter(s.printer_id, "control") ? (
          <Button type="button" size="xs" variant="ghost" disabled={cancel.isPending} onClick={() => cancel.mutate(s)}>
            {t("drying.cancel")}
          </Button>
        ) : null}
      </span>
      {reason || failure ? (
        <span className="col-span-full min-w-0 text-xs" title={reason ?? failure ?? undefined}>
          {reason ? <span className="text-muted-foreground">{reason}</span> : null}
          {failure ? <span className="text-destructive">{failure}</span> : null}
        </span>
      ) : null}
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
