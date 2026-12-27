/** Pick how much longer an expiring key should live; the secret stays the same. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";

const DAY = 86_400_000;
const CHOICES = [
  { days: 30, labelKey: "apiKeys.expiry.d30" },
  { days: 90, labelKey: "apiKeys.expiry.d90" },
  { days: 365, labelKey: "apiKeys.expiry.y1" },
];

export function ExtendKeyDialog({
  label,
  expiresAt,
  openedAt,
  onClose,
  onExtend,
}: {
  label: string;
  expiresAt: string | null;
  openedAt: number | null;
  onClose: () => void;
  onExtend: (days: number) => void;
}) {
  const { t } = useTranslation();
  const [picked, setPicked] = useState<number | null>(null);
  // The new expiry counts from now, so a choice has to reach past the current one.
  const later = (days: number) =>
    openedAt !== null && expiresAt !== null && openedAt + days * DAY > new Date(expiresAt).getTime();
  const usable = CHOICES.filter((c) => later(c.days));
  const days = usable.find((c) => c.days === picked)?.days ?? usable[0]?.days;
  return (
    <FormDialog open={openedAt !== null} onOpenChange={(open) => !open && onClose()} className="sm:max-w-sm">
      <DialogHeader>
        <DialogTitle>{t("apiKeys.extendTitle", { label })}</DialogTitle>
        <DialogDescription>{t("apiKeys.extendDesc")}</DialogDescription>
      </DialogHeader>
      {days === undefined ? (
        <p className="text-sm text-muted-foreground">{t("apiKeys.extendNone")}</p>
      ) : (
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="api-key-extend">{t("apiKeys.extendBy")}</Label>
          <select
            id="api-key-extend"
            className={nativeSelectClass}
            value={days}
            onChange={(e) => setPicked(Number(e.target.value))}
          >
            {CHOICES.map((c) => (
              <option key={c.days} value={c.days} disabled={!later(c.days)}>
                {t(c.labelKey)}
              </option>
            ))}
          </select>
        </div>
      )}
      <DialogFooter showCloseButton closeLabel={t("common.cancel")}>
        <Button
          type="button"
          disabled={days === undefined}
          onClick={() => {
            if (days === undefined) return;
            onClose();
            onExtend(days);
          }}
        >
          {t("apiKeys.extend")}
        </Button>
      </DialogFooter>
    </FormDialog>
  );
}
