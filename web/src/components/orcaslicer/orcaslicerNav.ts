/** Navigation helpers for OrcaSlicer (usable outside a router context). */

const LOCAL_HOSTS = ["localhost", "127.0.0.1", "[::1]", "::1"];

/** WebCodecs (the OrcaSlicer stream decoder) needs a secure context. */
export function isInsecureOrcaSlicerContext(loc: Pick<Location, "protocol" | "hostname"> = window.location): boolean {
  return loc.protocol !== "https:" && !LOCAL_HOSTS.includes(loc.hostname);
}

export type OrcaSlicerOpenMode = "tab" | "window";

export const ORCASLICER_MODE_KEY = "tdmm.orcaslicer.openMode";
const WINDOW_NAME = "tdmm-orcaslicer";

/** The last tab/window choice (default `tab`). */
export function readOrcaSlicerMode(): OrcaSlicerOpenMode {
  try {
    return localStorage.getItem(ORCASLICER_MODE_KEY) === "window" ? "window" : "tab";
  } catch {
    return "tab";
  }
}

export const ORCASLICER_PRINTER_KEY = "tdmm.orcaslicer.printerId";
const printerListeners = new Set<() => void>();

/** The last printer chosen for OrcaSlicer's preloaded filaments (null = none chosen yet). */
export function readOrcaSlicerPrinter(): number | null {
  try {
    const n = Number(localStorage.getItem(ORCASLICER_PRINTER_KEY));
    return Number.isInteger(n) && n > 0 ? n : null;
  } catch {
    return null;
  }
}

export function writeOrcaSlicerPrinter(id: number): void {
  try {
    localStorage.setItem(ORCASLICER_PRINTER_KEY, String(id));
  } catch {
    // Storage unavailable: the choice just isn't remembered.
  }
  printerListeners.forEach((l) => l());
}

/** `useSyncExternalStore` subscription so every menu shows the same choice at once. */
export function subscribeOrcaSlicerPrinter(listener: () => void): () => void {
  printerListeners.add(listener);
  return () => printerListeners.delete(listener);
}

let slicerWin: Window | null = null;

function isBlank(win: Window): boolean {
  try {
    return win.location.href === "about:blank";
  } catch {
    return false; // cross-origin: it's loaded, not blank
  }
}

/** Opens (or re-focuses) the single named OrcaSlicer tab or window and remembers the choice.
 * It loads the Selkies stream (`/slicer/`) directly, not in an iframe: inside one, Chrome reports
 * `pointerrawupdate` coordinates relative to the top-level page, which offsets pointer motion.
 * Call synchronously from a user gesture so the browser doesn't block it as a pop-up. `host` is
 * the window that received that gesture (a dock pop-out runs in this realm but has its own
 * activation, so the open must go through its `open`). Returns false when the browser blocked it.
 */
export function openOrcaSlicerWindow(mode: OrcaSlicerOpenMode = readOrcaSlicerMode(), host: Window = window): boolean {
  try {
    localStorage.setItem(ORCASLICER_MODE_KEY, mode);
  } catch {
    // Storage unavailable: the choice just isn't remembered.
  }
  if (slicerWin && slicerWin.closed === false) {
    // A named lookup with an empty URL finds the tab without navigating it. Chromium ignores a
    // `focus()` from a window other than the opener's, so every host goes through it.
    const found = host.open("", WINDOW_NAME);
    if (!found) return false;
    if (isBlank(found)) {
      // The lookup missed and made a blank tab: load the stream there rather than leave it blank.
      found.location.replace("/slicer/");
      slicerWin = found;
    }
    found.focus();
    return true;
  }
  const features = `popup,width=${host.screen.availWidth},height=${host.screen.availHeight}`;
  slicerWin = mode === "window" ? host.open("/slicer/", WINDOW_NAME, features) : host.open("/slicer/", WINDOW_NAME);
  return slicerWin !== null;
}

/** Navigates to a model in the app router. */
export function goToModel(slug: string): void {
  void import("@/router").then((m) => m.router.navigate({ to: "/models/$slug", params: { slug } }));
}

/** Test hook: forget the tracked slicer window. */
export function resetOrcaSlicerWindow(): void {
  slicerWin = null;
}
