import { Loader2Icon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { useDiscardGuard } from "@/components/ui/use-discard-guard";
import { cn } from "@/lib/utils";

/**
 * Sticky "N unsaved changes · Discard · Save" bar. Renders nothing while clean. Discard asks
 * for confirmation through the shared `useDiscardGuard` ("Discard changes?").
 */
export function SaveBar({
  count,
  onDiscard,
  onSave,
  saving,
  saveDisabled,
  saveLabel,
  className,
}: {
  /** Number of unsaved changes; 0 hides the bar. */
  count: number;
  onDiscard: () => void;
  onSave: () => void;
  saving?: boolean;
  saveDisabled?: boolean;
  saveLabel?: string;
  className?: string;
}) {
  const { t } = useTranslation();
  const { requestChange, confirm } = useDiscardGuard({
    onOpenChange: (open) => {
      if (!open) onDiscard();
    },
    dirty: count > 0,
    busy: saving,
  });
  if (count === 0) return null;
  return (
    <>
      <div
        role="region"
        aria-label={t("saveBar.label")}
        className={cn("sticky bottom-0 z-20 flex items-center gap-3 border-t bg-card/95 px-4 py-2.5 shadow-[0_-4px_12px_rgb(0_0_0/0.15)] backdrop-blur", className)}
      >
        <span className="flex-1 text-sm">{t("saveBar.unsaved", { count })}</span>
        <Button type="button" variant="ghost" size="sm" disabled={saving} onClick={() => requestChange(false)}>
          {t("saveBar.discard")}
        </Button>
        <Button type="button" size="sm" disabled={saving || saveDisabled} onClick={onSave}>
          {saving ? <Loader2Icon className="size-3.5 animate-spin" /> : null}
          {saveLabel ?? t("saveBar.save")}
        </Button>
      </div>
      {confirm}
    </>
  );
}
