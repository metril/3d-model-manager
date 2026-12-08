/** One compact line of what a project 3MF carries: printer · process ·
 * filament swatches · layer height / infill. Renders nothing for a file
 * without embedded settings. */
import { useTranslation } from "react-i18next";

import { useFilePlates } from "@/api/slicing";
import { layerLabel } from "@/components/print/printSettings";
import { safeColour } from "@/components/viewer/plates";

export function EmbeddedSettingsSummary({ fileId }: { fileId: number }) {
  const { t } = useTranslation();
  const embedded = useFilePlates(fileId).data?.embedded;
  if (!embedded) return null;
  const s = embedded.settings;
  const layer = s?.layer_height ?? embedded.layer_height;
  const parts = [
    embedded.printer_settings_id,
    embedded.print_settings_id,
    layer != null ? layerLabel(layer) : null,
    s?.sparse_infill_density ? `${s.sparse_infill_density} ${t("printSettings.infillShort")}` : null,
  ].filter(Boolean);
  const swatches = (embedded.filaments ?? []).filter((f) => safeColour(f.colour));
  if (parts.length === 0 && swatches.length === 0) return null;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground" data-testid="embedded-settings">
      <span className="font-medium text-foreground/80">{t("printSettings.embeddedTitle")}</span>
      {parts.length > 0 ? <span className="min-w-0 truncate" title={parts.join(" · ")}>{parts.join(" · ")}</span> : null}
      {swatches.map((f) => (
        <span
          key={f.slot}
          aria-label={f.settings_id ?? f.type ?? undefined}
          title={f.settings_id ?? f.type ?? undefined}
          className="size-3.5 shrink-0 rounded border border-border"
          style={{ backgroundColor: safeColour(f.colour) }}
        />
      ))}
    </div>
  );
}
