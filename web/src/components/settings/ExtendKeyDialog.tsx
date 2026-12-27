/** Pick how much longer an expiring key should live; the secret stays the same. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";

export function ExtendKeyDialog({
  label,
  open,
  onOpenChange,
  onExtend,
}: {
  label: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onExtend: (days: number) => void;
}) {
  const { t } = useTranslation();
  const [days, setDays] = useState("30");
  return (
    <FormDialog open={open} onOpenChange={onOpenChange} className="sm:max-w-sm">
      <DialogHeader>
        <DialogTitle>{t("apiKeys.extendTitle", { label })}</DialogTitle>
        <DialogDescription>{t("apiKeys.extendDesc")}</DialogDescription>
      </DialogHeader>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="api-key-extend">{t("apiKeys.extendBy")}</Label>
        <select id="api-key-extend" className={nativeSelectClass} value={days} onChange={(e) => setDays(e.target.value)}>
          <option value="30">{t("apiKeys.expiry.d30")}</option>
          <option value="90">{t("apiKeys.expiry.d90")}</option>
          <option value="365">{t("apiKeys.expiry.y1")}</option>
        </select>
      </div>
      <DialogFooter showCloseButton closeLabel={t("common.cancel")}>
        <Button
          type="button"
          onClick={() => {
            onOpenChange(false);
            onExtend(Number(days));
          }}
        >
          {t("apiKeys.extend")}
        </Button>
      </DialogFooter>
    </FormDialog>
  );
}
