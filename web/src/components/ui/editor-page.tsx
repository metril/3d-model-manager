import { useEffect, type FormEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Loader2Icon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useDiscardGuard } from "@/components/ui/use-discard-guard";

/** Two-column grid of equal-height `SettingsCard`s (give each card `className="h-full"`). */
export function EditorGrid({ children }: { children: ReactNode }) {
  return <div className="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-2">{children}</div>;
}

/**
 * Full-page editor overlay: header (name, type chip, meta, Discard / Save) over a scrolling
 * body of `SettingsCard`s. Closing (Discard, Esc) with unsaved changes asks through
 * `useDiscardGuard`; a programmatic `onOpenChange(false)` after a save bypasses it.
 */
export function EditorPage({
  open,
  onOpenChange,
  title,
  chip,
  meta,
  dirty,
  busy,
  saveLabel,
  saveDisabled,
  onSubmit,
  error,
  readOnly,
  actions,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  chip?: ReactNode;
  meta?: ReactNode;
  dirty?: boolean;
  busy?: boolean;
  saveLabel: string;
  saveDisabled?: boolean;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  error?: ReactNode;
  /** View only: fields are disabled, there is no Save and Discard reads Close. */
  readOnly?: boolean;
  /** Extra header buttons. */
  actions?: ReactNode;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const { requestChange, confirm } = useDiscardGuard({ onOpenChange, dirty, busy });
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) requestChange(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, requestChange]);
  if (!open) return null;
  return createPortal(
    <>
      <form
        role="dialog"
        aria-modal="true"
        aria-label={title}
        data-slot="editor-page"
        onSubmit={onSubmit}
        className="fixed inset-0 z-50 flex flex-col bg-background"
      >
        <header className="flex items-center gap-3 border-b px-6 py-3">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <h2 className="truncate text-lg font-semibold">{title}</h2>
              {chip ? <Badge variant="secondary">{chip}</Badge> : null}
              {dirty ? <span className="text-xs text-primary">{t("editorPage.unsaved")}</span> : null}
            </div>
            {meta ? <p className="truncate text-xs text-muted-foreground">{meta}</p> : null}
          </div>
          <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => requestChange(false)}>
            {readOnly ? t("common.close") : t("saveBar.discard")}
          </Button>
          {actions}
          {readOnly ? null : (
            <Button type="submit" size="sm" disabled={busy || saveDisabled}>
              {busy ? <Loader2Icon className="size-3.5 animate-spin" /> : null}
              {saveLabel}
            </Button>
          )}
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4">
          <div className="mx-auto flex max-w-5xl flex-col gap-4">
            {readOnly ? (
              <fieldset disabled className="contents">
                {children}
              </fieldset>
            ) : (
              children
            )}
            {error ? (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            ) : null}
          </div>
        </div>
      </form>
      {confirm}
    </>,
    document.body,
  );
}
