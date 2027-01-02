/**
 * A `ResizeObserver` for R3F's `<Canvas resize={{ polyfill }}>`. R3F measures
 * with the main window's observer, which stops reporting on a canvas in a dock
 * pop-out whenever the main window isn't being rendered (hidden, covered). This
 * one observes from the window that holds the element; call `relocate` when the
 * dock has moved it.
 */
export function createHostResizeObserver() {
  const live = new Set<HostResizeObserver>();
  class HostResizeObserver implements ResizeObserver {
    private readonly callback: ResizeObserverCallback;
    private readonly targets = new Set<Element>();
    private native: ResizeObserver | null = null;

    constructor(callback: ResizeObserverCallback) {
      this.callback = callback;
    }

    observe(target: Element) {
      this.targets.add(target);
      live.add(this);
      if (this.native) this.native.observe(target);
      else this.attach();
    }

    unobserve(target: Element) {
      this.targets.delete(target);
      this.native?.unobserve(target);
    }

    disconnect() {
      this.native?.disconnect();
      this.native = null;
      this.targets.clear();
      live.delete(this);
    }

    /** A new observer reports each target once, so this also re-measures. */
    attach() {
      this.native?.disconnect();
      const [first] = this.targets;
      const Native = first?.ownerDocument.defaultView?.ResizeObserver ?? window.ResizeObserver;
      this.native = new Native(this.callback);
      for (const target of this.targets) this.native.observe(target);
    }
  }
  return { Observer: HostResizeObserver, relocate: () => live.forEach((observer) => observer.attach()) };
}
