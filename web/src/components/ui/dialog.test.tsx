import { useState } from "react";
import { createPortal } from "react-dom";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import "@/i18n";

/** Opened by a plain button and unmounted on close, as most dialogs here are. */
function Opener({ container }: { container?: HTMLElement }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        open
      </button>
      {open && (
        <Dialog open onOpenChange={setOpen}>
          <DialogContent aria-describedby={undefined} container={container}>
            <DialogTitle>Title</DialogTitle>
            <button type="button">inside</button>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}

describe("Dialog focus", () => {
  it("goes back to what opened it", async () => {
    render(<Opener />);
    const open = screen.getByRole("button", { name: "open" });
    open.focus();
    fireEvent.click(open);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    await waitFor(() => expect(document.activeElement).toBe(open));
  });

  it("stays inside a dialog in another window", async () => {
    const frame = document.body.appendChild(document.createElement("iframe"));
    const doc = frame.contentDocument!;
    const host = doc.body.appendChild(doc.createElement("div"));
    render(createPortal(<Opener container={doc.body} />, host));
    fireEvent.click(host.querySelector("button")!);
    const buttons = [...doc.querySelector('[role="dialog"]')!.querySelectorAll("button")];
    buttons.at(-1)!.focus();
    fireEvent.keyDown(buttons.at(-1)!, { key: "Tab" });
    expect(doc.activeElement).toBe(buttons[0]);
    fireEvent.keyDown(buttons[0], { key: "Tab", shiftKey: true });
    expect(doc.activeElement).toBe(buttons.at(-1));
    frame.remove();
  });
});
