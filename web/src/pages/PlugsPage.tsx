/** `/print/plugs`: every smart plug (standalone or linked) with live state,
 * power draw, accumulated energy, a toggle, and add/edit for `settings:write`. */
import { PlugIcon } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import { usePlugs, usePlugToggle } from "@/api/ops";
import { usePrinters } from "@/api/printers";
import { PlugForm } from "@/components/plugs/PlugForm";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { PageContainer } from "@/components/ui/page-container";
import { Switch } from "@/components/ui/switch";
import { EMPTY_VALUE } from "@/lib/format";

export function PlugsPage() {
  const { t } = useTranslation();
  const auth = useAuth();
  const canEdit = auth.can("settings:write");
  const canControl = auth.can("printers:control");
  const plugs = usePlugs();
  const printers = usePrinters();
  const toggle = usePlugToggle();
  const [editing, setEditing] = useState<number | "new" | null>(null);
  const list = plugs.data ?? [];
  const printerName = (id: number | null) => printers.data?.find((p) => p.id === id)?.name;
  const metaText = (p: (typeof list)[number]) =>
    `${t(`plugsPage.kind.${p.kind}`, { defaultValue: p.kind })}${
      p.printer_id != null
        ? ` - ${printerName(p.printer_id) ?? t("plugsPage.printerId", { id: p.printer_id })}${p.controls_printer_power ? "" : ` ${t("plugsPage.accessory")}`}`
        : ` - ${t("plugsPage.standalone")}`
    }`;
  const totalW = list.reduce((a, p) => a + (p.last_power_w ?? 0), 0);
  const totalKwh = list.reduce((a, p) => a + p.energy_kwh, 0);

  return (
    <PageContainer width="default">
      <div className="flex items-center gap-3">
        <div className="min-w-0 flex-1">
          <h1 className="text-2xl font-semibold tracking-tight text-foreground">{t("plugsPage.title")}</h1>
          <p className="text-sm text-muted-foreground">
            {t("plugsPage.summary", { count: list.length, w: totalW.toFixed(0), kwh: totalKwh.toFixed(2) })}
          </p>
        </div>
        {canEdit && editing === null ? (
          <Button type="button" size="sm" onClick={() => setEditing("new")}>
            {t("plugsPage.add")}
          </Button>
        ) : null}
      </div>
      {editing === "new" ? (
        <Card>
          <CardContent className="pt-4">
            <PlugForm onDone={() => setEditing(null)} />
          </CardContent>
        </Card>
      ) : null}
      {list.length === 0 && editing === null ? <p className="text-sm text-muted-foreground">{t("plugsPage.empty")}</p> : null}
      {list.map((p) => {
        const on = p.last_state === "on";
        const label = p.name || t("plugsPage.fallbackName", { id: p.id });
        return (
          <Card key={p.id} data-testid="plug-card" className="py-3">
            <CardContent className="@container space-y-3">
              {editing === p.id ? (
                <PlugForm plug={p} onDone={() => setEditing(null)} />
              ) : (
                // icon | name | state | [meta | power | energy | edit] | switch; the bracketed
                // group wraps to its own line in a narrow card but keeps fixed columns.
                <div className="grid grid-cols-[1rem_minmax(0,1fr)_4.5rem_2rem] items-center gap-x-2 gap-y-1 @3xl:gap-x-3 text-sm @3xl:grid-cols-[1rem_minmax(6rem,1fr)_4.5rem_13rem_4rem_5.5rem_4.5rem_2rem]">
                  <PlugIcon className="size-4 text-muted-foreground" />
                  <span className="min-w-0 truncate font-medium" title={label}>{label}</span>
                  <span className="font-medium">{p.last_state ? (on ? t("plugsPage.on") : t("plugsPage.off")) : t("plugsPage.unknown")}</span>
                  <div className="order-last col-[2/-1] grid grid-cols-[4rem_5.5rem_minmax(0,1fr)] items-center gap-x-3 @3xl:contents">
                    <span className="col-span-full min-w-0 truncate text-muted-foreground @3xl:col-auto @3xl:pl-3" title={metaText(p)}>
                      {metaText(p)}
                    </span>
                    <span className="tabular-nums text-muted-foreground @3xl:text-right">
                      {p.last_power_w != null ? `${p.last_power_w.toFixed(0)} W` : EMPTY_VALUE}
                    </span>
                    <span className="tabular-nums text-muted-foreground @3xl:text-right">{p.energy_kwh.toFixed(2)} kWh</span>
                    <span className="justify-self-end">
                      {canEdit ? (
                        <Button type="button" size="sm" variant="ghost" onClick={() => setEditing(p.id)}>
                          {p.orphaned ? t("plugsPage.relink") : t("common.edit")}
                        </Button>
                      ) : null}
                    </span>
                  </div>
                  <Switch
                    aria-label={t("plugsPage.power", { label })}
                    checked={on}
                    disabled={!canControl || (p.orphaned && !canEdit) || toggle.isPending}
                    onCheckedChange={(v) => toggle.mutate({ id: p.id, on: v })}
                  />
                  {p.orphaned || p.last_error ? (
                    <div className="order-last col-[2/-1] flex flex-wrap items-center gap-2">
                      {p.orphaned ? (
                        <Badge variant="outline" className="border-warning bg-warning/10 text-warning">
                          {t("plugsPage.orphaned")}
                        </Badge>
                      ) : null}
                      {p.last_error ? (
                        <p role="alert" className="text-xs text-destructive">
                          {p.last_error}
                        </p>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              )}
            </CardContent>
          </Card>
        );
      })}
    </PageContainer>
  );
}
