import { useEffect, type ReactNode } from "react";
import { XIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { SaveBar } from "@/components/ui/save-bar";
import { useDiscardGuard } from "@/components/ui/use-discard-guard";

/**
 * 420px right pane for editing a small item (spool, tag, category, material) in place of a
 * dialog: header, scrolling body, footer save bar. Closing (X / Esc) with unsaved changes asks
 * through `useDiscardGuard`.
 */
export function SidePane({
  open,
  onOpenChange,
  title,
  description,
  dirtyCount = 0,
  saving,
  onSave,
  onDiscard,
  saveLabel,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: ReactNode;
  description?: ReactNode;
  /** Unsaved changes in the form; shows the footer save bar when > 0. */
  dirtyCount?: number;
  saving?: boolean;
  onSave?: () => void;
  /** Resets the form to the saved values (defaults to closing the pane). */
  onDiscard?: () => void;
  saveLabel?: string;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const { requestChange, confirm } = useDiscardGuard({ onOpenChange, dirty: dirtyCount > 0, busy: saving });
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") requestChange(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, requestChange]);
  if (!open) return null;
  return (
    <aside
      role="complementary"
      aria-label={typeof title === "string" ? title : t("sidePane.label")}
      data-slot="side-pane"
      className="fixed inset-y-0 right-0 z-40 flex w-[420px] max-w-full flex-col border-l bg-card shadow-2xl"
    >
      <header className="flex items-start justify-between gap-3 border-b px-4 py-3">
        <div className="min-w-0">
          <h2 className="truncate text-base font-semibold">{title}</h2>
          {description ? <p className="text-xs text-muted-foreground">{description}</p> : null}
        </div>
        <Button type="button" size="icon-sm" variant="ghost" aria-label={t("sidePane.close")} onClick={() => requestChange(false)}>
          <XIcon className="size-4" />
        </Button>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto p-4">{children}</div>
      {onSave ? <SaveBar count={dirtyCount} saving={saving} onSave={onSave} onDiscard={onDiscard ?? (() => onOpenChange(false))} saveLabel={saveLabel} className="static" /> : null}
      {confirm}
    </aside>
  );
}
