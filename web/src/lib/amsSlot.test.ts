import { describe, expect, it } from "vitest";

import { amsSlotLabel } from "./amsSlot";

describe("amsSlotLabel", () => {
  it("numbers AMS, AMS HT and external from 1", () => {
    expect(amsSlotLabel(0, 0)).toBe("AMS 1-1");
    expect(amsSlotLabel(1, 3)).toBe("AMS 2-4");
    expect(amsSlotLabel(128, 0)).toBe("AMS HT 1");
    expect(amsSlotLabel(130, 0)).toBe("AMS HT 3");
    expect(amsSlotLabel(255, 254)).toBe("External");
  });
});
