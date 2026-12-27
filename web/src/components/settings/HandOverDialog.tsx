/** Admin: give a person's (or ownerless) items to someone else, optionally
 * before deleting that person. Counts come from a dry run. */
import { useState } from "react";

import { useQueries, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { assignOwnership, OWNED_TYPES, type OwnedType } from "@/api/admin";
import { ApiError } from "@/api/client";
import type { UserAdminOut } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { nativeSelectClass } from "@/components/ui/native-select";

interface Props {
  users: UserAdminOut[];
  /** Whose row the dialog was opened from. */
  user: UserAdminOut;
  /** Offer the hand-over as part of deleting `user`. */
  onDelete?: () => Promise<unknown>;
  onClose: () => void;
}

const NONE = "";

export function HandOverDialog({ users, user, onDelete, onClose }: Props) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  /** `NONE` = items without an owner. */
  const [from, setFrom] = useState(String(user.id));
  const [to, setTo] = useState(NONE);
  const [skipped, setSkipped] = useState<ReadonlySet<OwnedType>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fromUser = from === NONE ? null : Number(from);
  const counts = useQueries({
    queries: OWNED_TYPES.map((type) => ({
      queryKey: ["admin", "ownership", type, fromUser, to],
      queryFn: () => assignOwnership({ type, from_user: fromUser, to_user: Number(to), dry_run: true }),
      enabled: to !== NONE,
    })),
  });
  const rows = counts.flatMap((q) => (q.data && q.data.count > 0 ? [q.data] : []));
  const chosen = rows.filter((r) => !skipped.has(r.type));
  const total = chosen.reduce((n, r) => n + r.count, 0);
  const counting = to !== NONE && counts.some((q) => q.isLoading);
  const failed = counts.some((q) => q.isError);

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      if (to !== NONE) {
        for (const r of chosen) {
          await assignOwnership({ type: r.type, from_user: fromUser, to_user: Number(to) });
        }
      }
      await onDelete?.();
      if (total > 0) toast.success(t("settingsUsers.handOver.done", { count: total }));
      await qc.invalidateQueries();
      onClose();
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : t("settingsUsers.handOver.failed"));
      setBusy(false);
    }
  }

  const ready = !busy && !counting && !failed && (onDelete ? true : to !== NONE && total > 0);

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>
            {onDelete
              ? t("settingsUsers.handOver.deleteTitle", { name: user.username })
              : t("settingsUsers.handOver.title")}
          </DialogTitle>
          <DialogDescription>
            {onDelete ? t("settingsUsers.handOver.deleteDesc") : t("settingsUsers.handOver.desc")}
          </DialogDescription>
        </DialogHeader>
        {!onDelete && (
          <label className="flex flex-col gap-1.5 text-sm">
            {t("settingsUsers.handOver.from")}
            <select
              className={nativeSelectClass}
              value={from}
              onChange={(e) => {
                setFrom(e.target.value);
                if (e.target.value === to) setTo(NONE);
              }}
            >
              <option value={NONE}>{t("settingsUsers.handOver.noOwner")}</option>
              {users.map((u) => (
                <option key={u.id} value={u.id}>
                  {u.username}
                </option>
              ))}
            </select>
          </label>
        )}
        <label className="flex flex-col gap-1.5 text-sm">
          {t("settingsUsers.handOver.to")}
          <select className={nativeSelectClass} value={to} onChange={(e) => setTo(e.target.value)}>
            <option value={NONE}>
              {onDelete ? t("settingsUsers.handOver.nobody") : t("settingsUsers.handOver.choose")}
            </option>
            {users
              .filter((u) => u.is_active && String(u.id) !== from)
              .map((u) => (
                <option key={u.id} value={u.id}>
                  {u.username}
                </option>
              ))}
          </select>
        </label>
        {to !== NONE && !counting && !failed && rows.length === 0 && (
          <p className="text-sm text-muted-foreground">{t("settingsUsers.handOver.nothing")}</p>
        )}
        {rows.map((r) => (
          <label key={r.type} className="flex items-center gap-2 text-sm">
            <Checkbox
              checked={!skipped.has(r.type)}
              onCheckedChange={(on) => {
                const next = new Set(skipped);
                if (on === true) next.delete(r.type);
                else next.add(r.type);
                setSkipped(next);
              }}
            />
            {t(`settingsUsers.handOver.types.${r.type}`)}
            <span className="ml-auto tabular-nums">{r.count}</span>
          </label>
        ))}
        {(error || failed) && (
          <p role="alert" className="text-sm text-destructive">
            {error ?? t("settingsUsers.handOver.failed")}
          </p>
        )}
        <DialogFooter showCloseButton>
          <Button type="button" variant={onDelete ? "destructive" : "default"} disabled={!ready} onClick={confirm}>
            {onDelete ? t("settingsUsers.confirmDelete") : t("settingsUsers.handOver.confirm", { count: total })}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
