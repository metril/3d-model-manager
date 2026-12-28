/** Delete what is ticked, after saying how many go and how many stay. */
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useDeleteMany, useDeletePreview } from "@/api/hardware";
import type { HardwareDeleteIn, HardwareDeleteOut } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { failure } from "@/lib/hardware";

const WHY = ["not_yours", "in_guide", "in_stock"] as const;

export function BulkDeleteDialog({ chosen, onClose, onDone }: { chosen: HardwareDeleteIn; onClose: () => void; onDone: () => void }) {
  const { t } = useTranslation();
  const preview = useDeletePreview(chosen);
  const remove = useDeleteMany();
  const kept = (of: HardwareDeleteOut) => {
    const reasons = WHY.filter((why) => of.kept[why]).map((why) => t(`hardwarePage.bulkDelete.${why}`, { count: of.kept[why] }));
    return reasons.length ? ` ${t("hardwarePage.bulkDelete.kept", { reasons: reasons.join(", ") })}` : "";
  };
  // A count being taken again is not one to act on.
  const found = preview.isFetching || preview.isError ? undefined : preview.data;
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onClose()}
      destructive
      title={t("hardwarePage.bulkDelete.title")}
      description={
        preview.isError
          ? failure(preview.error, t("hardwarePage.bulkDelete.failed"))
          : !found
            ? t("hardwarePage.bulkDelete.counting")
            : (found.deleted ? t("hardwarePage.bulkDelete.will", { count: found.deleted }) : t("hardwarePage.bulkDelete.none")) + kept(found)
      }
      confirmLabel={t("common.delete")}
      confirmDisabled={!found?.deleted}
      pending={remove.isPending}
      onConfirm={() =>
        remove.mutate(chosen, {
          onSuccess: (done) => {
            toast.success(t("hardwarePage.bulkDelete.done", { count: done.deleted }) + kept(done));
            onDone();
          },
        })
      }
    />
  );
}
