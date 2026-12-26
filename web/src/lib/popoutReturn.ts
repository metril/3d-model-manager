/** A pop-out closed without `beforeunload` is only noticed by dockview after its
 * document is destroyed, which strips the moved panel's event listeners (React's
 * included) and its WebGL context. `pagehide` still fires while it is alive, so
 * hand dockview the `beforeunload` it docks on. */
export function returnOnPagehide(popout: Window): void {
  popout.addEventListener("pagehide", () => popout.dispatchEvent(new Event("beforeunload")), { once: true });
}
