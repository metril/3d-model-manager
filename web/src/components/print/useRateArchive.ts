import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useArchiveVerdict, usePatchArchive, type VerdictIn } from "@/api/archives";
import { ApiError } from "@/api/client";
import type { ArchiveOut, ArchiveVerdict } from "@/api/types";
import { archiveRating, manualOverride } from "@/lib/rating";

/** Rate, change or clear (`null`) a print through the verdict endpoint, with a toast whose Undo
 * restores the previous rating, its failure reason and any hand-set result Bad had replaced. */
export function useRateArchive(source: NonNullable<VerdictIn["source"]> = "card") {
  const { t } = useTranslation();
  const verdict = useArchiveVerdict(true);
  const patch = usePatchArchive(true);
  const fail = (e: unknown) => toast.error(e instanceof ApiError ? e.detail : t("archiveX.verdict.failed"));

  const rate = async (archive: ArchiveOut, next: ArchiveVerdict | null): Promise<boolean> => {
    const prev = archiveRating(archive);
    const prevReason = archive.run?.failure_reason ?? null;
    const manual = manualOverride(archive);
    try {
      await verdict.mutateAsync({ id: archive.id, verdict: next, source });
    } catch (e) {
      fail(e);
      return false;
    }
    const undo = async () => {
      try {
        await verdict.mutateAsync({
          id: archive.id,
          verdict: prev,
          source,
          ...(prev === "bad" ? { failure_reason: prevReason } : {}),
        });
        if (manual != null && (prev === "bad" || next === "bad")) await patch.mutateAsync({ id: archive.id, patch: { result_override: manual } });
      } catch (e) {
        fail(e);
      }
    };
    const message = next === "good" ? "markedGood" : next === "bad" ? "markedBad" : "cleared";
    // One toast per archive: a newer rating replaces an older one (and its Undo).
    toast.success(t(`archiveX.verdict.${message}`), { id: `rating-${archive.id}`, action: { label: t("archiveX.verdict.undo"), onClick: () => void undo() } });
    return true;
  };

  return { rate, pending: verdict.isPending || patch.isPending };
}
