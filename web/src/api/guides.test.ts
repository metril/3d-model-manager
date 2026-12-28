import { afterEach, expect, it, vi } from "vitest";

import { api, ApiError } from "@/api/client";
import { emptiedGuideVersion, fetchGuide } from "@/api/guides";

afterEach(() => vi.restoreAllMocks());

it("reads 404 no_guide as none, and other errors as errors", async () => {
  const get = vi.spyOn(api, "get").mockRejectedValue(new ApiError(404, "none yet", "no_guide"));
  await expect(fetchGuide(1)).resolves.toBeNull();
  get.mockRejectedValue(new ApiError(404, "no such version", "not_found"));
  await expect(fetchGuide(1)).rejects.toThrow("no such version");
});

it("keeps the version of an emptied guide", async () => {
  const error = new ApiError(404, "none", "no_guide");
  error.etag = '"v4"';
  const get = vi.spyOn(api, "get").mockRejectedValue(error);
  await expect(fetchGuide(7)).resolves.toBeNull();
  expect(emptiedGuideVersion(7)).toBe(4);
  get.mockResolvedValue({});
  await fetchGuide(7);
  expect(emptiedGuideVersion(7)).toBeNull();
});
