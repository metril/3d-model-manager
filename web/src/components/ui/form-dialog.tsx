import { useRef, type ComponentProps } from "react";

import { Dialog, DialogContent } from "@/components/ui/dialog";
import { useDiscardGuard } from "@/components/ui/use-discard-guard";

type FormDialogProps = Omit<ComponentProps<typeof DialogContent>, "dismissable"> & {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Unsaved edits: closing asks "Discard changes?" first. */
  dirty?: boolean;
  /** Save/upload/sync running: closing is ignored. */
  busy?: boolean;
};

/** What had the focus; for a menu's item, gone with the menu, its button. */
function openerOf(doc: Document): HTMLElement | null {
  const active = doc.activeElement as HTMLElement | null;
  const menu = active?.closest('[role="menu"]');
  return menu ? doc.getElementById(menu.getAttribute("aria-labelledby") ?? "") : active;
}

/**
 * Dialog for edit forms: outside click never dismisses it (dismissable=false)
 * and Escape goes through the same guard as the explicit close paths (X,
 * Cancel): blocked while `busy`, confirmed while `dirty`, instant when clean. A programmatic `onOpenChange(false)` by the caller (e.g. after a
 * successful save) bypasses the guard.
 */
export function FormDialog({ open, onOpenChange, dirty, busy, children, ...contentProps }: FormDialogProps) {
  const { requestChange, confirm } = useDiscardGuard({ onOpenChange, dirty, busy });
  // Opened without a `DialogTrigger`, so Radix has nowhere to return the focus.
  const opener = useRef<HTMLElement | null>(null);
  return (
    <>
      <Dialog open={open} onOpenChange={requestChange}>
        <DialogContent
          dismissable={false}
          {...contentProps}
          onOpenAutoFocus={(e) => {
            contentProps.onOpenAutoFocus?.(e);
            // The dialog's own document: it may be a pop-out window's.
            opener.current = openerOf((e.target as HTMLElement).ownerDocument);
          }}
          onCloseAutoFocus={(e) => {
            contentProps.onCloseAutoFocus?.(e);
            if (e.defaultPrevented || !opener.current?.isConnected) return;
            e.preventDefault();
            opener.current.focus();
          }}
          onEscapeKeyDown={(e) => {
            contentProps.onEscapeKeyDown?.(e);
            requestChange(false);
          }}
        >
          {children}
        </DialogContent>
      </Dialog>
      {confirm}
    </>
  );
}
