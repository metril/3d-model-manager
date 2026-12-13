/** Paginated notification delivery log with a status filter. */
import { useTranslation } from "react-i18next";
import { useState } from "react";

import { useNotificationCatalog, useNotificationLog } from "@/api/notifications";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { nativeSelectClass } from "@/components/ui/native-select";

const PAGE = 50;
const STATUSES = ["sent", "failed", "queued", "digested", "quiet"];

export function LogViewer() {
  const { t } = useTranslation();
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const catalog = useNotificationCatalog();
  const eventLabels = new Map((catalog.data?.events ?? []).map((e) => [e.id, e.label]));
  const log = useNotificationLog({ status, limit: PAGE, offset });
  const total = log.data?.total ?? 0;
  const items = log.data?.items ?? [];

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("settingsNotifLog.title")}</CardTitle>
        <CardDescription>{t("settingsNotifLog.description")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex items-center gap-2">
          <Label htmlFor="nl-status">{t("settingsNotifLog.status")}</Label>
          <select
            id="nl-status"
            className={nativeSelectClass}
            value={status}
            onChange={(e) => {
              setStatus(e.target.value);
              setOffset(0);
            }}
          >
            <option value="">{t("settingsNotifLog.all")}</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {t(`settingsNotifLog.statusValue.${s}`, { defaultValue: s })}
              </option>
            ))}
          </select>
        </div>
        {log.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {t("settingsNotifLog.loadError")}
          </p>
        ) : items.length === 0 && !log.isLoading ? (
          <p className="text-sm text-muted-foreground">{t("settingsNotifLog.empty")}</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("settingsNotifLog.time")}</TableHead>
                <TableHead>{t("settingsNotifLog.channel")}</TableHead>
                <TableHead>{t("settingsNotifLog.event")}</TableHead>
                <TableHead>{t("settingsNotifLog.status")}</TableHead>
                <TableHead>{t("settingsNotifLog.error")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((it) => (
                <TableRow key={it.id}>
                  <TableCell>{new Date(it.sent_at).toLocaleString()}</TableCell>
                  <TableCell>{it.channel_name ?? "—"}</TableCell>
                  <TableCell>{eventLabels.get(it.event) ?? it.event}</TableCell>
                  <TableCell>{t(`settingsNotifLog.statusValue.${it.status}`, { defaultValue: it.status })}</TableCell>
                  <TableCell className="text-destructive">{it.error ?? ""}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
        <div className="flex items-center gap-2 text-sm">
          <Button size="sm" variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
            {t("settingsNotifLog.previous")}
          </Button>
          <span className="text-muted-foreground">
            {t("settingsNotifLog.range", { from: total === 0 ? 0 : offset + 1, to: Math.min(offset + PAGE, total), total })}
          </span>
          <Button size="sm" variant="outline" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>
            {t("settingsNotifLog.next")}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
