import { describe, expect, it } from "vitest";

import { tabMenuItems } from "./lockGatingHooks";

describe("tabMenuItems", () => {
  it("offers only pop-out while locked", () => {
    expect(tabMenuItems(true)).toEqual(["popout"]);
  });
  it("offers the full menu when unlocked", () => {
    expect(tabMenuItems(false)).toEqual(["popout", "maximize", "separator", "close"]);
  });
});
