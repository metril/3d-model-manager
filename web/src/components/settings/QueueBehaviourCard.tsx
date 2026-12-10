/** Settings -> Printer "Queue behaviour" card (`GET/PUT /settings/queue`). */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "@/api/client";
import { useQueueSettings, useUpdateQueueSettings } from "@/api/queue";
import { useSettingsFormEntry } from "@/components/settings/useSettingsForm";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";

export function QueueBehaviourCard() {
  const { t } = useTranslation();
  const settings = useQueueSettings();
  const update = useUpdateQueueSettings();
  const [plateClear, setPlateClear] = useState(false);
  const [headsUp, setHeadsUp] = useState("5");
  const [seeded, setSeeded] = useState(false);
  const [error, setError] = useState(false);
  const [saved, setSaved] = useState(false);

  // Seed once from the first server snapshot (render-time, not an effect).
  if (settings.data && !seeded) {
    setPlateClear(settings.data.require_plate_clear);
    setHeadsUp(String(settings.data.pause_heads_up_min));
    setSeeded(true);
  }

  const basePlate = settings.data?.require_plate_clear ?? false;
  const baseHeadsUp = String(settings.data?.pause_heads_up_min ?? 5);
  const plateChanged = seeded && plateClear !== basePlate;
  const headsUpChanged = seeded && headsUp !== baseHeadsUp;

  function validHeadsUp(): number | null {
    const n = Number(headsUp);
    const ok = headsUp.trim() !== "" && Number.isInteger(n) && n >= 1 && n <= 120;
    setError(!ok);
    return ok ? n : null;
  }

  function save(): Promise<unknown> | undefined {
    const n = validHeadsUp();
    if (n === null) return undefined;
    return update.mutateAsync({ require_plate_clear: plateClear, pause_heads_up_min: n }).then(() => setSaved(true));
  }

  const { managed } = useSettingsFormEntry("queue-behaviour", {
    count: Number(plateChanged) + Number(headsUpChanged),
    save,
    discard: () => {
      setPlateClear(basePlate);
      setHeadsUp(baseHeadsUp);
      setError(false);
    },
  });

  if (settings.isLoading || (!seeded && !settings.isError)) return <Skeleton className="h-40 w-full rounded-xl" />;
  if (settings.isError) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>{t("queueSched.behaviour_card.title")}</CardTitle>
          <CardDescription>
            {settings.error instanceof ApiError ? settings.error.detail : t("queueSched.behaviour_card.loadError")}
          </CardDescription>
        </CardHeader>
      </Card>
    );
  }

  const resetLabel = t("editorPage.reset");
  const yesNo = (v: boolean) => (v ? t("editorPage.on") : t("editorPage.off"));
  return (
    <SettingsCard title={t("queueSched.behaviour_card.title")} description={t("queueSched.behaviour_card.description")}>
      <SettingsRow label={t("queueSched.behaviour_card.plateClear")} changed={plateChanged} was={yesNo(basePlate)} resetLabel={resetLabel} onReset={() => setPlateClear(basePlate)}>
        {(id) => (
          <Switch
            id={id}
            checked={plateClear}
            onCheckedChange={(v) => {
              setSaved(false);
              setPlateClear(v);
            }}
          />
        )}
      </SettingsRow>
      <SettingsRow
        label={t("queueSched.behaviour_card.headsUp")}
        controlId="qb-heads-up"
        hint={t("queueSched.behaviour_card.headsUpHint")}
        changed={headsUpChanged}
        was={baseHeadsUp}
        resetLabel={resetLabel}
        onReset={() => setHeadsUp(baseHeadsUp)}
      >
        {(id) => (
          <Input
            id={id}
            type="number"
            value={headsUp}
            onChange={(e) => {
              setSaved(false);
              setHeadsUp(e.target.value);
            }}
          />
        )}
      </SettingsRow>
      {error ? (
        <p role="alert" className="col-span-2 pb-2 text-sm text-destructive">
          {t("queueSched.behaviour_card.errHeadsUp")}
        </p>
      ) : null}
      {update.isError ? (
        <p role="alert" className="col-span-2 pb-2 text-sm text-destructive">
          {update.error instanceof ApiError ? update.error.detail : t("queueSched.behaviour_card.saveError")}
        </p>
      ) : null}
      {!managed ? (
        <div className="col-span-2 flex items-center gap-3 py-2">
          <Button type="button" onClick={() => void save()} disabled={update.isPending}>
            {t("queueSched.behaviour_card.save")}
          </Button>
          {saved ? <span className="text-sm text-muted-foreground">{t("queueSched.behaviour_card.saved")}</span> : null}
        </div>
      ) : null}
    </SettingsCard>
  );
}
