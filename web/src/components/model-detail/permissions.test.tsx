import { describe, expect, it } from "vitest";

import { canEditModel, canSliceModel } from "./permissions";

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

describe("canSliceModel", () => {
  const me = (id: number, role: string, permissions: string[]) =>
    ({ data: { id, role, permissions }, can: (p: string) => role === "admin" || permissions.includes(p) }) as unknown as Parameters<typeof canSliceModel>[0];

  it("needs printers:print and ownership (or admin)", () => {
    const mine = { created_by_user_id: 1 };
    expect(canSliceModel(me(1, "member", ["printers:print"]), mine)).toBe(true);
    expect(canSliceModel(me(2, "member", ["printers:print"]), mine)).toBe(false);
    expect(canSliceModel(me(1, "member", []), mine)).toBe(false);
    expect(canSliceModel(me(2, "admin", []), mine)).toBe(true);
    expect(canSliceModel(me(1, "member", ["printers:print"]), { created_by_user_id: null })).toBe(false);
  });
});
