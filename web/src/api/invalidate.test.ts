import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";

import { invalidateRunData } from "@/api/invalidate";

describe("invalidateRunData", () => {
  it("invalidates archives, prints, overview, stats, models and projects", () => {
    const qc = new QueryClient();
    const spy = vi.spyOn(qc, "invalidateQueries");
    invalidateRunData(qc);
    expect(spy.mock.calls.map((c) => c[0]?.queryKey)).toEqual([
      ["archives"],
      ["prints"],
      ["printers", "overview"],
      ["stats"],
      ["models"],
      ["projects"],
    ]);
  });
});
