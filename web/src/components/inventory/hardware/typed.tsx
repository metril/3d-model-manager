/** Typed sizes: adding what was recognised, and examples to start from. */
import { toast } from "sonner";
import { useTranslation } from "react-i18next";

import { useAddHardware } from "@/api/hardware";
import type { HardwareOut, HardwareSuggestion } from "@/api/types";
import { failure } from "@/lib/hardware";

export const EXAMPLES = ["M3x8 socket head", "608 bearing", "insert M3 4 4.6"];

export function useAddSuggestion(onAdded: (hardware: HardwareOut) => void) {
  const { t } = useTranslation();
  const add = useAddHardware();
  const failed = (error: unknown) => toast.error(failure(error, t("guideEditor.saveFailed")));
  return {
    isPending: add.isPending,
    add: (suggestion: HardwareSuggestion) => {
      if (add.isPending) return;
      add.mutateAsync({ spec: suggestion.spec }).then(
        (result) => (result.item ? onAdded(result.item) : failed(result.error)),
        failed,
      );
    },
  };
}
