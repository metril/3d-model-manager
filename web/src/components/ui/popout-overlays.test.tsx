import { act, fireEvent, render, waitFor, within } from "@testing-library/react";
import { createPortal } from "react-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Dialog, DialogContent, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { OverflowMenu } from "@/components/ui/overflow-menu";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { PortalContainerContext } from "@/lib/portalContainer";
import { RelocateContext, createRelocateEmitter } from "@/lib/windowRelocate";

// The iframe stands in for a dock pop-out: its nodes are instances of the iframe
// window's `Node`, not the main window's.
function popout(children: React.ReactNode) {
  const iframe = document.createElement("iframe");
  document.body.appendChild(iframe);
  const body = iframe.contentWindow!.document.body;
  const outside = body.ownerDocument.createElement("button");
  outside.textContent = "outside";
  body.appendChild(outside);
  const mount = body.ownerDocument.createElement("div");
  body.appendChild(mount);
  render(
    <PortalContainerContext.Provider value={body}>{createPortal(children, mount)}</PortalContainerContext.Provider>,
  );
  const win = iframe.contentWindow! as unknown as { HTMLElement: typeof HTMLElement };
  // jsdom lacks these; Radix Select calls them.
  Object.assign(win.HTMLElement.prototype, {
    hasPointerCapture: () => false,
    releasePointerCapture: () => {},
    setPointerCapture: () => {},
    scrollIntoView: () => {},
  });
  return {
    body,
    outside,
    q: within(body),
    // Modal layers defer the dismissal to the click that follows the pointerdown.
    pointerDownOutside: () => {
      fireEvent.pointerDown(outside, { button: 0 });
      fireEvent.pointerUp(outside, { button: 0 });
      fireEvent.click(outside, { button: 0 });
    },
    escape: () => fireEvent.keyDown(body.ownerDocument.activeElement ?? body, { key: "Escape" }),
    win,
  };
}

afterEach(() => {
  document.body.querySelectorAll("iframe").forEach((f) => f.remove());
});

const tick = () => act(() => new Promise((r) => setTimeout(r, 10)));

describe("overlays hosted in a pop-out window", () => {
  it("dropdown menu closes on outside click and restores body pointer-events", async () => {
    const run = vi.fn();
    const p = popout(<OverflowMenu groups={[{ items: [{ id: "a", label: "Alpha", onSelect: run }] }]} />);
    fireEvent.pointerDown(p.q.getByRole("button", { name: /more actions/i }), { button: 0 });
    expect(await p.q.findByRole("menuitem", { name: "Alpha" })).toBeInTheDocument();
    expect(p.body.style.pointerEvents).toBe("none");
    await tick();
    p.pointerDownOutside();
    await waitFor(() => expect(p.q.queryByRole("menuitem")).toBeNull());
    expect(p.body.style.pointerEvents).not.toBe("none");
  });

  it("dropdown menu closes on Escape and item click works", async () => {
    const run = vi.fn();
    const p = popout(<OverflowMenu groups={[{ items: [{ id: "a", label: "Alpha", onSelect: run }] }]} />);
    const trigger = p.q.getByRole("button", { name: /more actions/i });
    fireEvent.pointerDown(trigger, { button: 0 });
    await p.q.findByRole("menuitem", { name: "Alpha" });
    p.escape();
    await waitFor(() => expect(p.q.queryByRole("menuitem")).toBeNull());
    expect(p.body.style.pointerEvents).not.toBe("none");
    fireEvent.pointerDown(trigger, { button: 0 });
    fireEvent.click(await p.q.findByRole("menuitem", { name: "Alpha" }));
    expect(run).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(p.body.style.pointerEvents).not.toBe("none"));
  });

  it("select closes on outside click", async () => {
    const p = popout(
      <Select>
        <SelectTrigger aria-label="pick">
          <SelectValue placeholder="x" />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="a">Alpha</SelectItem>
        </SelectContent>
      </Select>,
    );
    fireEvent.keyDown(p.q.getByRole("combobox", { name: "pick" }), { key: "Enter" });
    expect(await p.q.findByRole("option", { name: "Alpha" })).toBeInTheDocument();
    await tick();
    p.pointerDownOutside();
    await waitFor(() => expect(p.q.queryByRole("option")).toBeNull());
    expect(p.body.style.pointerEvents).not.toBe("none");
  });

  it("dialog closes on outside click", async () => {
    const p = popout(
      <Dialog>
        <DialogTrigger>open</DialogTrigger>
        <DialogContent>
          <DialogTitle>Hello</DialogTitle>
        </DialogContent>
      </Dialog>,
    );
    fireEvent.click(p.q.getByText("open"));
    expect(await p.q.findByText("Hello")).toBeInTheDocument();
    await tick();
    p.pointerDownOutside();
    await waitFor(() => expect(p.q.queryByText("Hello")).toBeNull());
    expect(p.body.style.pointerEvents).not.toBe("none");
  });

  it("menus close when the panel relocates between windows", async () => {
    const emitter = createRelocateEmitter();
    const p = popout(
      <RelocateContext.Provider value={emitter}>
        <OverflowMenu groups={[{ items: [{ id: "a", label: "Alpha" }] }]} />
      </RelocateContext.Provider>,
    );
    fireEvent.pointerDown(p.q.getByRole("button", { name: /more actions/i }), { button: 0 });
    await p.q.findByRole("menuitem", { name: "Alpha" });
    act(() => emitter.emit());
    await waitFor(() => expect(p.q.queryByRole("menuitem")).toBeNull());
  });

  // The patched @radix-ui/react-tooltip must listen on the trigger's window.
  it.each([
    [
      "the pointer leaves the trigger",
      (p: ReturnType<typeof popout>, trigger: HTMLElement) => {
        fireEvent.pointerLeave(trigger, { clientX: 0, clientY: 0 });
        fireEvent.pointerMove(p.outside, { clientX: 500, clientY: 500 });
      },
    ],
    ["the pop-out scrolls", (p: ReturnType<typeof popout>) => fireEvent.scroll(p.body.ownerDocument)],
    [
      "the pointer leaves the window",
      (p: ReturnType<typeof popout>) => fireEvent.pointerOut(p.outside, { relatedTarget: null }),
    ],
  ])("tooltip closes when %s", async (_, leave) => {
    const p = popout(
      <TooltipProvider delayDuration={0}>
        <Tooltip>
          <TooltipTrigger>hover me</TooltipTrigger>
          <TooltipContent>Tip</TooltipContent>
        </Tooltip>
      </TooltipProvider>,
    );
    const trigger = p.q.getByRole("button", { name: "hover me" });
    fireEvent.pointerMove(trigger, { pointerType: "mouse" });
    expect(await p.q.findByRole("tooltip")).toBeInTheDocument();
    await tick();
    act(() => void leave(p, trigger));
    await waitFor(() => expect(p.q.queryByRole("tooltip")).toBeNull());
  });
});
