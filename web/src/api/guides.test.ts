import { afterEach, expect, it, vi } from "vitest";

import { api, ApiError } from "@/api/client";
import { fetchGuide } from "@/api/guides";

afterEach(() => vi.restoreAllMocks());

it("reads 404 no_guide as none, and other errors as errors", async () => {
  const get = vi.spyOn(api, "get").mockRejectedValue(new ApiError(404, "none yet", "no_guide"));
  await expect(fetchGuide(1)).resolves.toBeNull();
  get.mockRejectedValue(new ApiError(404, "no such version", "not_found"));
  await expect(fetchGuide(1)).rejects.toThrow("no such version");
});
