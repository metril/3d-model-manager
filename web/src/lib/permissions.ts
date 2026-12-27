import type { TFunction } from "i18next";

import type { Me } from "@/api/auth";

export type Perm =
  | "admin"
  | "library:write"
  | "inventory:write"
  | "printers:print"
  | "printers:control"
  | "queue:review"
  | "settings:write"
  | "billing:manage";

/** Whether `me` holds `perm` (admins hold `admin` plus whatever the server resolved). */
export function can(me: Me | undefined, perm: Perm): boolean {
  if (!me) return false;
  return me.role === "admin" || !!me.permissions?.includes(perm);
}

/** Admin or the row's creator, mirroring the server's `require_owner_or_admin`. */
export function isOwnerOrAdmin(me: Me | undefined, createdByUserId: number | null | undefined): boolean {
  if (!me) return false;
  return can(me, "admin") || (createdByUserId != null && createdByUserId === me.id);
}

/** Perm `printers:{kind}` AND per-printer ACL (`printer_access === null` = all printers). */
export function canPrinter(me: Me | undefined, printerId: number, kind: "print" | "control"): boolean {
  if (!me || !can(me, kind === "print" ? "printers:print" : "printers:control")) return false;
  if (me.printer_access === null) return true;
  return me.printer_access[String(printerId)]?.[kind] === true;
}

/** Whether a print `me` is about to send would need review (P7 review/
 * billing plan): an admin, or anyone who can review their own work
 * (`queue:review`), never needs it -- mirrors the server's own
 * `app.services.review.needs_review`. `printerId` is the chosen target, or
 * `null` when none is picked yet (fans out over every printer in `me`'s own
 * ACL that flags `requires_review`). This is a client-side best-effort
 * hint only -- `PrintDialog` falls back to the server's 409 `queue_required`
 * either way. */
export function needsReview(me: Me | undefined, printerId: number | null): boolean {
  if (!me) return false;
  if (me.role === "admin" || can(me, "queue:review")) return false;
  if (!me.printer_access) return false;
  if (printerId != null) {
    return me.printer_access[String(printerId)]?.requires_review === true;
  }
  return Object.values(me.printer_access).some((flags) => flags.requires_review === true);
}

/** Whether the server says the caller may change this item (`can_edit` on list and detail responses:
 * the person who added it or an admin; admins only for shared lists). */
export function canEditItem(item: { can_edit?: boolean } | null | undefined): boolean {
  return item?.can_edit === true;
}

/** How many of a bulk action's rows were skipped as someone else's. */
export function skippedNotOwner(result: { results: ReadonlyArray<{ code?: string | null }> }): number {
  return result.results.filter((r) => r.code === "not_owner").length;
}

/** Whether `me` may rate / annotate an archive: the server's `can_edit`, else admin, the print's owner,
 * or, for a print nobody owns, print access to its printer. Mirrors the server's `require_writer`. */
export function canRateArchive(
  me: Me | undefined,
  archive: { created_by_user_id: number | null; printer_id: number | null; can_edit?: boolean },
): boolean {
  if (!me) return false;
  if (archive.can_edit != null) return archive.can_edit;
  if (isOwnerOrAdmin(me, archive.created_by_user_id)) return true;
  return archive.created_by_user_id == null && archive.printer_id != null && canPrinter(me, archive.printer_id, "print");
}

/** `message`, plus how many bulk rows were left alone as someone else's. */
export function withSkipped(t: TFunction, message: string, skipped: number): string {
  if (!skipped) return message;
  return `${message.replace(/\.$/, "")}. ${t("ownership.skipped", { count: skipped })}`;
}

/** Whether `me` may move queued prints ahead of other people's (server: admin or `queue:review`). */
export function mayJumpQueue(me: Me | undefined): boolean {
  return can(me, "queue:review") || can(me, "admin");
}

/** "Added by X. Only ... can change it." for a read-only view. */
export function readOnlyText(t: TFunction, username: string | null | undefined): string {
  const note = t("ownership.readOnly");
  return username ? `${t("ownership.addedBy", { name: username })}. ${note}` : note;
}
