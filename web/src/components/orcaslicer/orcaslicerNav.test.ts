import { beforeEach, describe, expect, it, vi } from "vitest";

import { isInsecureOrcaSlicerContext, openOrcaSlicerWindow, resetOrcaSlicerWindow } from "@/components/orcaslicer/orcaslicerNav";

describe("isInsecureOrcaSlicerContext", () => {
  it("allows https and localhost, flags plain http elsewhere", () => {
    expect(isInsecureOrcaSlicerContext({ protocol: "https:", hostname: "tdmm.lan" })).toBe(false);
    expect(isInsecureOrcaSlicerContext({ protocol: "http:", hostname: "localhost" })).toBe(false);
    expect(isInsecureOrcaSlicerContext({ protocol: "http:", hostname: "tdmm.lan" })).toBe(true);
  });
});

describe("openOrcaSlicerWindow host", () => {
  const fakeHost = (open: ReturnType<typeof vi.fn>) => ({ open, screen: { availWidth: 800, availHeight: 600 } }) as unknown as Window;
  const winOpen = vi.fn();

  beforeEach(() => {
    resetOrcaSlicerWindow();
    winOpen.mockReset();
    vi.stubGlobal("open", winOpen);
  });

  it("opens through the given host, sized from its screen, never the main window", () => {
    const open = vi.fn().mockReturnValue({ closed: false, focus: vi.fn() });
    expect(openOrcaSlicerWindow("window", fakeHost(open))).toBe(true);
    expect(open).toHaveBeenCalledWith("/slicer/", "tdmm-orcaslicer", "popup,width=800,height=600");
    expect(winOpen).not.toHaveBeenCalled();
  });

  it("reports a blocked pop-up", () => {
    expect(openOrcaSlicerWindow("tab", fakeHost(vi.fn().mockReturnValue(null)))).toBe(false);
  });

  it("refocuses from a pop-out host by name, without navigating", () => {
    const tab = { closed: false, focus: vi.fn(), location: { href: "http://x/slicer/", replace: vi.fn() } };
    const open = vi.fn().mockReturnValue(tab);
    const host = fakeHost(open);
    openOrcaSlicerWindow("tab", host);
    expect(openOrcaSlicerWindow("tab", host)).toBe(true);
    expect(open).toHaveBeenCalledTimes(2);
    expect(open).toHaveBeenLastCalledWith("", "tdmm-orcaslicer");
    expect(tab.focus).toHaveBeenCalled();
    expect(tab.location.replace).not.toHaveBeenCalled();
  });

  it("looks the tab up by name from the main window too, even when a pop-out opened it", () => {
    const tab = { closed: false, focus: vi.fn(), location: { href: "http://x/slicer/", replace: vi.fn() } };
    openOrcaSlicerWindow("tab", fakeHost(vi.fn().mockReturnValue(tab)));
    winOpen.mockReturnValue(tab);
    expect(openOrcaSlicerWindow("tab")).toBe(true);
    expect(winOpen).toHaveBeenCalledTimes(1);
    expect(winOpen).toHaveBeenCalledWith("", "tdmm-orcaslicer");
    expect(tab.focus).toHaveBeenCalled();
  });

  it("reports false when the refocus lookup is blocked", () => {
    const tab = { closed: false, focus: vi.fn(), location: { href: "http://x/slicer/" } };
    const open = vi.fn().mockReturnValueOnce(tab).mockReturnValueOnce(null);
    const host = fakeHost(open);
    openOrcaSlicerWindow("tab", host);
    expect(openOrcaSlicerWindow("tab", host)).toBe(false);
  });

  it("navigates and tracks a blank tab the lookup created, never leaving it blank", () => {
    const first = { closed: false, focus: vi.fn(), location: { href: "http://x/slicer/", replace: vi.fn() } };
    const blank = { closed: false, focus: vi.fn(), location: { href: "about:blank", replace: vi.fn() } };
    const open = vi.fn().mockReturnValueOnce(first).mockReturnValueOnce(blank).mockReturnValue(blank);
    const host = fakeHost(open);
    openOrcaSlicerWindow("tab", host);
    expect(openOrcaSlicerWindow("tab", host)).toBe(true);
    expect(blank.location.replace).toHaveBeenCalledWith("/slicer/");
    expect(blank.focus).toHaveBeenCalled();
    blank.location.href = "http://x/slicer/";
    openOrcaSlicerWindow("tab", host); // now tracked: refocus only
    expect(blank.location.replace).toHaveBeenCalledTimes(1);
  });
});
