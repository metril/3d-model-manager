import { useState, type ComponentProps } from "react";

import { usePortalContainer } from "@/lib/portalContainer";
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
  // Read while rendering: a field with `autoFocus` takes the focus before any
  // effect or `onOpenAutoFocus` could see it. The document may be a pop-out's.
  const panel = usePortalContainer();
  const current = () => openerOf((contentProps.container ?? panel)?.ownerDocument ?? document);
  const [from, setFrom] = useState(() => ({ open, opener: open ? current() : null }));
  if (from.open !== open) setFrom({ open, opener: open ? current() : from.opener });
  return (
    <>
      <Dialog open={open} onOpenChange={requestChange}>
        <DialogContent
          dismissable={false}
          {...contentProps}
          onCloseAutoFocus={(e) => {
            contentProps.onCloseAutoFocus?.(e);
            if (e.defaultPrevented || !from.opener?.isConnected) return;
            e.preventDefault();
            from.opener.focus();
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
