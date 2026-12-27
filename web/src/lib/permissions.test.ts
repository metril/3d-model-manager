import { describe, expect, it } from "vitest";

import type { Me } from "@/api/auth";
import { can, canPrinter, canRateArchive } from "@/lib/permissions";

const base: Me = {
  id: 1,
  username: "u",
  display_name: null,
  email: null,
  role: "member",
  permissions: [],
  groups: [],
  has_password: true,
  printer_access: {},
};
const adminMe: Me = {
  ...base,
  role: "admin",
  permissions: ["admin", "billing:manage", "printers:control"],
  printer_access: null,
};
const viewerMe: Me = { ...base, role: "viewer", permissions: [] };
const memberMe: Me = { ...base };

describe("permissions", () => {
  it("admin can everything", () => expect(can(adminMe, "billing:manage")).toBe(true));
  it("viewer cannot write", () => expect(can(viewerMe, "library:write")).toBe(false));
  it("group-granted admin perm works for a member", () => {
    const me: Me = { ...memberMe, permissions: ["admin"] };
    expect(can(me, "admin")).toBe(true);
  });
  it("undefined me can nothing", () => expect(can(undefined, "admin")).toBe(false));
  it("canPrinter needs perm and acl", () => {
    const me: Me = {
      ...memberMe,
      permissions: ["printers:print"],
      printer_access: { "3": { print: true, control: false, requires_review: false } },
    };
    expect(canPrinter(me, 3, "print")).toBe(true);
    expect(canPrinter(me, 3, "control")).toBe(false);
    expect(canPrinter(me, 4, "print")).toBe(false);
    expect(canPrinter(adminMe, 99, "control")).toBe(true);
  });
});

describe("canRateArchive", () => {
  const arch = { created_by_user_id: 9, printer_id: 4 };
  const printer = { ...base, permissions: ["printers:print"], printer_access: { "4": { print: true, control: false, requires_review: false } } };
  it("admins and the creator can rate", () => {
    expect(canRateArchive(adminMe, arch)).toBe(true);
    expect(canRateArchive({ ...base, id: 9 }, arch)).toBe(true);
  });
  it("needs printers:print and print access for a print nobody owns", () => {
    expect(canRateArchive(printer, arch)).toBe(false);
    const ownerless = { created_by_user_id: null, printer_id: 4 };
    expect(canRateArchive(printer, ownerless)).toBe(true);
    expect(canRateArchive({ ...printer, printer_access: {} }, arch)).toBe(false);
    expect(canRateArchive({ ...printer, permissions: [] }, arch)).toBe(false);
    expect(canRateArchive({ ...printer, printer_access: { "4": { print: false, control: true, requires_review: false } } }, arch)).toBe(false);
  });
  it("viewers and signed-out cannot", () => {
    expect(canRateArchive(viewerMe, arch)).toBe(false);
    expect(canRateArchive(undefined, arch)).toBe(false);
  });
});
