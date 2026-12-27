import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

import "@testing-library/jest-dom/vitest";
import "@/i18n";

// Tests are written for a jsdom without `matchMedia` (added in jsdom 31.1):
// `useMediaQuery` then uses its fallback instead of evaluating against jsdom's
// default 1024px window. A test that needs a match stubs its own.
if (typeof window !== "undefined") {
  Object.defineProperty(window, "matchMedia", { value: undefined, writable: true, configurable: true });
}

// Vitest isn't run with `test.globals: true`, so testing-library's
// auto-cleanup (which detects a global `afterEach`) never registers on its
// own — without this, DOM from one test leaks into the next.
afterEach(() => cleanup());
