/** Per-user email opt-ins for print events (T8a). Hidden until SMTP is configured. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useEmailPrefs, useUpdateEmailPrefs, type EmailPrefs, type EmailPrefsOut } from "@/api/notifications";
import { useSettingsFormEntry } from "@/components/settings/useSettingsForm";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

const ROWS: { key: keyof EmailPrefs; label: string }[] = [
  { key: "notify_print_start", label: "emailPrefs.start" },
  { key: "notify_print_complete", label: "emailPrefs.complete" },
  { key: "notify_print_failed", label: "emailPrefs.failed" },
  { key: "notify_print_stopped", label: "emailPrefs.stopped" },
  // Shown only when the server returns it.
  { key: "api_key_expiry", label: "emailPrefs.keyExpiry" },
];

export function EmailPrefsCard() {
  const prefs = useEmailPrefs();
  const data = prefs.data;
  if (!data?.smtp_configured) return null;
  return <Form data={data} />;
}

function Form({ data }: { data: EmailPrefsOut }) {
  const { t } = useTranslation();
  const update = useUpdateEmailPrefs();
  const rows = ROWS.filter(({ key }) => data[key] !== undefined);
  const pick = (d: EmailPrefs) => Object.fromEntries(rows.map(({ key }) => [key, d[key]])) as unknown as EmailPrefs;
  const [staged, setStaged] = useState<Partial<Record<keyof EmailPrefs, boolean>>>({});
  const value = (key: keyof EmailPrefs) => (staged[key] ?? data[key]) as boolean;
  const count = rows.filter(({ key }) => value(key) !== data[key]).length;
  const body = () => ({ ...pick(data), ...Object.fromEntries(rows.map(({ key }) => [key, value(key)])) });
  const { managed } = useSettingsFormEntry("email-prefs", {
    count,
    save: async () => {
      await update.mutateAsync(body());
      setStaged({});
    },
    discard: () => setStaged({}),
  });

  function toggle(key: keyof EmailPrefs, v: boolean) {
    if (managed) setStaged((p) => ({ ...p, [key]: v }));
    else update.mutate({ ...pick(data), [key]: v });
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("emailPrefs.title")}</CardTitle>
        <CardDescription>{t("emailPrefs.description")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-2">
        {!data.has_email && <p className="text-sm text-muted-foreground">{t("emailPrefs.noEmail")}</p>}
        {rows.map(({ key, label }) => (
          <label key={key} className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={value(key)}
              disabled={update.isPending}
              onChange={(e) => toggle(key, e.target.checked)}
            />
            {t(label)}
          </label>
        ))}
        {update.isError && (
          <p role="alert" className="text-sm text-destructive">
            {t("emailPrefs.saveFailed")}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
