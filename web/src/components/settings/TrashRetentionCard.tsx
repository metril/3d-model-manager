/** Settings -> Storage -> how long trashed models are kept before the daily auto-purge. */
import { useTranslation } from "react-i18next";
import { useState } from "react";

import { useAppSettings, useUpdateAppSettings } from "@/api/appSettings";
import { ApiError } from "@/api/client";
import type { AppSettings } from "@/api/types";
import { useAdoptServer } from "@/components/settings/useAdoptServer";
import { useSettingsFormEntry } from "@/components/settings/useSettingsForm";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { Skeleton } from "@/components/ui/skeleton";

export function TrashRetentionCard() {
  const settings = useAppSettings();
  if (settings.isLoading) return <Skeleton className="h-40 w-full rounded-xl" />;
  if (!settings.data) return null;
  return <Form initial={settings.data} />;
}

function Form({ initial }: { initial: AppSettings }) {
  const { t } = useTranslation();
  const update = useUpdateAppSettings();
  const baseline = String(initial.trash_retention_days);
  const [days, setDays] = useState(baseline);
  useAdoptServer(baseline, days, setDays);
  const n = Number(days);
  const invalid = days.trim() === "" || !Number.isInteger(n) || n < 0 || n > 3650;
  const dirty = days !== baseline;
  const { managed } = useSettingsFormEntry("trash-retention", {
    count: dirty ? 1 : 0,
    save: () => (invalid ? undefined : update.mutateAsync({ trash_retention_days: n })),
    discard: () => setDays(baseline),
  });

  return (
    <SettingsCard title={t("settingsTrash.title")} description={t("settingsTrash.description")}>
      <SettingsRow
        label={t("settingsTrash.label")}
        controlId="trash-retention"
        changed={dirty}
        was={baseline}
        resetLabel={t("editorPage.reset")}
        onReset={() => setDays(baseline)}
      >
        {(id) => (
          <Input id={id} type="number" min={0} max={3650} value={days} onChange={(e) => setDays(e.target.value)} aria-invalid={invalid} />
        )}
      </SettingsRow>
      {invalid ? (
        <p role="alert" className="col-span-2 pb-2 text-xs text-destructive">
          {t("settingsTrash.invalid")}
        </p>
      ) : null}
      {!managed ? (
        <div className="col-span-2 flex items-center gap-3 py-2">
          <Button type="button" disabled={invalid || update.isPending} onClick={() => update.mutate({ trash_retention_days: n })}>
            {update.isPending ? t("settingsTrash.saving") : t("common.save")}
          </Button>
          {update.isSuccess && <p className="text-sm text-success">{t("settingsTrash.saved")}</p>}
        </div>
      ) : null}
      {update.isError && (
        <p role="alert" className="col-span-2 pb-2 text-sm text-destructive">
          {update.error instanceof ApiError ? update.error.detail : t("settingsTrash.saveError")}
        </p>
      )}
    </SettingsCard>
  );
}
