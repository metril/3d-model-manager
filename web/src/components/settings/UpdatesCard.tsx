import { useState } from "react";
import { Trans, useTranslation } from "react-i18next";
import { useAuth } from "@/api/auth";
import { useCheckUpdateNow, useOpsSettings, useSaveOpsSettings, useUpdateInfo } from "@/api/ops";
import { useSettingsFormEntry } from "@/components/settings/useSettingsForm";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { SwitchRow } from "@/components/ui/switch-row";

export function UpdatesCard() {
  const { t } = useTranslation();
  const auth = useAuth();
  const isAdmin = auth.can("admin");
  const info = useUpdateInfo();
  const ops = useOpsSettings();
  const save = useSaveOpsSettings();
  const checkNow = useCheckUpdateNow();
  const u = info.data;
  const [staged, setStaged] = useState<boolean | null>(null);
  const current = ops.data?.update_check_enabled;
  const count = staged !== null && current !== undefined && staged !== current ? 1 : 0;
  const { managed } = useSettingsFormEntry("updates", {
    count,
    save: async () => {
      if (staged === null) return;
      await save.mutateAsync({ update_check_enabled: staged });
      setStaged(null);
    },
    discard: () => setStaged(null),
  });

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("settingsUpdates.title")}</CardTitle>
        <CardDescription>{t("settingsUpdates.description")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {u ? (
          <>
            <p className="text-sm">
              <Trans
                i18nKey="settingsUpdates.versions"
                components={{ cur: <span className="font-mono" />, latest: <span className="font-mono" /> }}
                values={{ cur: u.current, latest: u.latest ?? t("settingsUpdates.unknown") }}
              />
            </p>
            {u.checking ? (
              <p className="text-sm text-muted-foreground">{t("settingsUpdates.checking")}</p>
            ) : u.update_available ? (
              <p className="text-sm font-medium text-primary">
                {t("settingsUpdates.available")}{" "}
                {u.url ? (
                  <a href={u.url} target="_blank" rel="noreferrer" className="underline">
                    {t("settingsUpdates.releaseNotes")}
                  </a>
                ) : null}
              </p>
            ) : (
              <p className="text-sm text-muted-foreground">{t("settingsUpdates.upToDate")}</p>
            )}
            {u.error ? (
              <p role="alert" className="text-sm text-destructive">
                {u.error}
              </p>
            ) : null}
          </>
        ) : info.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {t("settingsUpdates.checkError")}
          </p>
        ) : null}
        {ops.data ? (
          <SwitchRow
            id="upd-enabled"
            label={t("settingsUpdates.checkLabel")}
            checked={staged ?? ops.data.update_check_enabled}
            onCheckedChange={(v) => (managed ? setStaged(v) : save.mutate({ update_check_enabled: v }))}
          />
        ) : null}
        {isAdmin ? (
          <Button variant="outline" size="sm" disabled={checkNow.isPending} onClick={() => checkNow.mutate()}>
            {t("settingsUpdates.checkNow")}
          </Button>
        ) : null}
        {isAdmin ? (
          <Button asChild variant="outline" size="sm">
            <a href="/api/admin/support-bundle" download>
              {t("settingsUpdates.supportBundle")}
            </a>
          </Button>
        ) : null}
      </CardContent>
    </Card>
  );
}
