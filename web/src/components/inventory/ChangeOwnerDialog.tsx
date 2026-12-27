/** Admin: give the selected spools to another person. */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAdminUsers, useAssignOwnership } from "@/api/admin";
import { ApiError } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

type Props = { ids: number[]; open: boolean; onOpenChange: (open: boolean) => void; onDone: () => void };

export function ChangeOwnerDialog({ open, onOpenChange, ...rest }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-sm">{open ? <Form {...rest} close={() => onOpenChange(false)} /> : null}</DialogContent>
    </Dialog>
  );
}

function Form({ ids, onDone, close }: { ids: number[]; onDone: () => void; close: () => void }) {
  const { t } = useTranslation();
  const users = useAdminUsers();
  const assign = useAssignOwnership();
  const [to, setTo] = useState("");

  function submit() {
    assign.mutate(
      { type: "spools", ids, to_user: Number(to) },
      {
        onSuccess: (res) => {
          toast.success(t("ownership.ownerChanged", { count: res.count }));
          onDone();
          close();
        },
      },
    );
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{t("ownership.changeOwnerTitle", { count: ids.length })}</DialogTitle>
        <DialogDescription>{t("ownership.changeOwnerDesc")}</DialogDescription>
      </DialogHeader>
      <Select aria-label={t("ownership.newOwner")} value={to} onValueChange={setTo}>
        <SelectTrigger aria-label={t("ownership.newOwner")} className="w-full">
          <SelectValue placeholder={t("ownership.newOwner")} />
        </SelectTrigger>
        <SelectContent>
          {(users.data ?? [])
            .filter((u) => u.is_active)
            .map((u) => (
              <SelectItem key={u.id} value={String(u.id)}>
                {u.username}
              </SelectItem>
            ))}
        </SelectContent>
      </Select>
      {users.isError || assign.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {assign.error instanceof ApiError ? assign.error.detail : t("ownership.changeOwnerFailed")}
        </p>
      ) : null}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={close}>
          {t("common.cancel")}
        </Button>
        <Button type="button" disabled={!to || assign.isPending} onClick={submit}>
          {t("ownership.changeOwnerApply")}
        </Button>
      </DialogFooter>
    </>
  );
}
