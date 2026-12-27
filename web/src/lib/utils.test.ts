import { expect, test } from "vitest";

import { cn } from "@/lib/utils";

test("a later text size keeps the line height set before it", () => {
  expect(cn("text-sm leading-none", "text-xs")).toBe("leading-none text-xs");
});

test("a later line height or size still replaces an earlier one", () => {
  expect(cn("leading-none", "leading-5")).toBe("leading-5");
  expect(cn("text-sm", "text-xs")).toBe("text-xs");
});
