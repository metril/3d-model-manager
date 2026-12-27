import { describe, expect, it } from "vitest";

import { cleanName } from "@/lib/untrusted";

describe("cleanName", () => {
  it("drops control, bidi and zero-width characters", () => {
    expect(cleanName("Cla\u202Eude\u200B\u0007 \u2066Code\n\tx\u3164")).toBe("Claude Code x");
  });
  it("shortens long names without splitting a character", () => {
    const out = cleanName("😀".repeat(200));
    expect([...out]).toHaveLength(60);
    expect(out.endsWith("…")).toBe(true);
  });
  it("limits stacked combining marks and keeps markup as text", () => {
    expect([...cleanName(`a${"\u0301".repeat(50)}`).normalize("NFD")]).toHaveLength(3);
    expect(cleanName("<img src=x>")).toBe("<img src=x>");
  });
});
