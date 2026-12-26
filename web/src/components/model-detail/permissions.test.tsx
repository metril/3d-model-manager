import { describe, expect, it } from "vitest";

import { canEditModel } from "./permissions";

const auth = (id: number, perms: string[]) =>
  ({ data: { id }, can: (p: string) => perms.includes(p) }) as unknown as Parameters<typeof canEditModel>[0];

describe("canEditModel", () => {
  const mine = { created_by_user_id: 1 };
  it("needs library:write and ownership (or admin)", () => {
    expect(canEditModel(auth(1, ["library:write"]), mine)).toBe(true);
    expect(canEditModel(auth(2, ["library:write"]), mine)).toBe(false);
    expect(canEditModel(auth(1, []), mine)).toBe(false);
    expect(canEditModel(auth(2, ["library:write", "admin"]), mine)).toBe(true);
    expect(canEditModel(auth(1, ["library:write"]), { created_by_user_id: null })).toBe(false);
  });
});
