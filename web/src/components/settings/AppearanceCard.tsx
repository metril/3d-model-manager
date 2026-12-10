import { useTheme } from "next-themes";
import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { useSettingsFormEntry } from "@/components/settings/useSettingsForm";
import { Button } from "@/components/ui/button";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { ACCENTS, STYLES, useAppearance } from "@/lib/appearanceCore";
import { LANGUAGES } from "@/i18n";
import { cn } from "@/lib/utils";

const MODES = ["light", "dark", "system"] as const;

// Swatches mirror the hues (shared L/C) in index.css (`:root[data-accent=...]`).
const SWATCH: Record<(typeof ACCENTS)[number], string> = {
  teal: "oklch(0.62 0.11 192)",
  blue: "oklch(0.62 0.11 255)",
  orange: "oklch(0.62 0.11 50)",
  green: "oklch(0.62 0.11 150)",
  purple: "oklch(0.62 0.11 300)",
  red: "oklch(0.62 0.11 20)",
};

function Group({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-2">
      {children}
    </div>
  );
}

interface Pending {
  mode?: string;
  style?: string;
  accent?: string;
  lang?: string;
}

/** Settings -> Appearance: mode x style x accent. Per-browser, stored in
 * localStorage (mode by next-themes, style/accent by `lib/appearance`). Under the Settings page's
 * save bar the choices are staged and applied on Save; standalone they apply at once. */
export function AppearanceCard() {
  const { theme, setTheme } = useTheme();
  const { style, accent, setStyle, setAccent } = useAppearance();
  const { t, i18n } = useTranslation();
  const [pending, setPending] = useState<Pending>({});

  const current = { mode: theme ?? "system", style, accent, lang: i18n.resolvedLanguage ?? "en" };
  const shown = { ...current, ...pending };
  const keys = (Object.keys(pending) as (keyof Pending)[]).filter((k) => pending[k] !== current[k]);

  function apply(p: Pending) {
    if (p.mode !== undefined) setTheme(p.mode);
    if (p.style !== undefined) setStyle(p.style as typeof style);
    if (p.accent !== undefined) setAccent(p.accent as typeof accent);
    if (p.lang !== undefined) void i18n.changeLanguage(p.lang);
  }

  const { managed } = useSettingsFormEntry("appearance", {
    count: keys.length,
    save: () => {
      apply(pending);
      setPending({});
    },
    discard: () => setPending({}),
  });

  function choose(key: keyof Pending, value: string) {
    if (managed) setPending((p) => ({ ...p, [key]: value }));
    else apply({ [key]: value });
  }
  const resetLabel = t("editorPage.reset");
  const row = (key: keyof Pending) => ({
    changed: managed && keys.includes(key),
    was: <span className="capitalize">{current[key]}</span>,
    resetLabel,
    onReset: () =>
      setPending((p) => {
        const next = { ...p };
        delete next[key];
        return next;
      }),
  });

  return (
    <SettingsCard title={t("settings.appearance.title")} description={t("settings.appearance.desc")}>
      <SettingsRow label={t("settings.appearance.mode")} width="full" {...row("mode")}>
        <Group label={t("settings.appearance.mode")}>
          {MODES.map((mode) => (
            <Button
              key={mode}
              type="button"
              size="sm"
              variant={shown.mode === mode ? "default" : "outline"}
              aria-pressed={shown.mode === mode}
              onClick={() => choose("mode", mode)}
              className="capitalize"
            >
              {mode}
            </Button>
          ))}
        </Group>
      </SettingsRow>
      <SettingsRow label={t("settings.appearance.style")} width="full" {...row("style")}>
        <Group label={t("settings.appearance.style")}>
          {STYLES.map((value) => (
            <Button
              key={value}
              type="button"
              size="sm"
              variant={shown.style === value ? "default" : "outline"}
              aria-pressed={shown.style === value}
              onClick={() => choose("style", value)}
              className="capitalize"
            >
              {value}
            </Button>
          ))}
        </Group>
      </SettingsRow>
      <SettingsRow label={t("settings.appearance.accent")} width="full" {...row("accent")}>
        <Group label={t("settings.appearance.accent")}>
          {ACCENTS.map((value) => (
            <button
              key={value}
              type="button"
              aria-label={value}
              aria-pressed={shown.accent === value}
              title={value}
              onClick={() => choose("accent", value)}
              style={{ backgroundColor: SWATCH[value] }}
              className={cn(
                "size-7 rounded-full border-2 border-transparent outline-offset-2 focus-visible:outline-2",
                shown.accent === value && "border-foreground",
              )}
            />
          ))}
        </Group>
      </SettingsRow>
      <SettingsRow label={t("settings.appearance.language")} width="full" controlId="ui-language" hint={undefined} {...row("lang")}>
        {(id) => (
          <select
            id={id}
            value={shown.lang}
            onChange={(e) => choose("lang", e.target.value)}
            className="block h-8 w-full rounded-lg border border-input bg-background ps-2 text-sm"
          >
            {Object.entries(LANGUAGES).map(([code, name]) => (
              <option key={code} value={code}>
                {name}
              </option>
            ))}
          </select>
        )}
      </SettingsRow>
      <p className="col-span-2 pb-2 text-xs text-muted-foreground">{t("settings.appearance.contribute")}</p>
    </SettingsCard>
  );
}
