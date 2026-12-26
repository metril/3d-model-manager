import { afterEach, describe, expect, it, vi } from "vitest";

import { fetchAssembly } from "@/api/assemblies";

function respond(status: number, body = "") {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(status === 204 ? null : body, { status })));
}

afterEach(() => vi.unstubAllGlobals());

describe("fetchAssembly", () => {
  it("reads 204, 404 and an empty document as no assembly", async () => {
    for (const [status, body] of [[204, ""], [404, '{"detail":"Not Found"}'], [200, '{"components":[],"views":[]}']] as const) {
      respond(status, body);
      await expect(fetchAssembly(1)).resolves.toBeNull();
    }
  });

  it("returns a document", async () => {
    respond(200, '{"components":[{"id":"a"}],"views":[]}');
    await expect(fetchAssembly(1)).resolves.toMatchObject({ components: [{ id: "a" }] });
  });
});
