import { useState } from "react";
import { toast } from "sonner";
import { useTranslation } from "react-i18next";

import { ApiError } from "@/api/client";
import { useUpdateServerSettings, type ServerSettingsOut } from "@/api/serverSettings";
import { DisabledReason } from "@/components/settings/server/DisabledReason";
import { Field } from "@/components/settings/server/Field";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";

export function HardwareLibraryCard({ data }: { data: ServerSettingsOut }) {
  const { t } = useTranslation();
  const save = useUpdateServerSettings();
  const current = data.config.hardware_library_url ?? "";
  const [value, setValue] = useState(current);
  const url = value.trim();
  const valid = url === "" || /^https:\/\/[^\s/]+/.test(url);
  const dirty = url !== current;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("settings.server.hardwareLibrary.title")}</CardTitle>
        <CardDescription>{t("settings.server.hardwareLibrary.desc")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <Field id="srv-hardware-library" label={t("settings.server.hardwareLibrary.label")} field="hardware_library_url" seeded={data.seeded_from_env}>
          <Input id="srv-hardware-library" value={value} placeholder="https://example.com/index.json" onChange={(e) => setValue(e.target.value)} />
        </Field>
        <p role="alert" className="min-h-5 text-sm text-destructive">{valid ? "" : t("settings.server.hardwareLibrary.invalid")}</p>
        <DisabledReason reason={!dirty ? t("settings.server.noChanges") : null}>
          <Button
            type="button"
            disabled={!dirty || !valid || save.isPending}
            onClick={() =>
              save.mutate(
                { hardware_library_url: url },
                {
                  onSuccess: () => toast.success(t("settings.server.saved")),
                  onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("settings.server.saveError")),
                },
              )
            }
          >
            {t("settings.server.save")}
          </Button>
        </DisabledReason>
      </CardContent>
    </Card>
  );
}
