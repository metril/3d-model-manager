import { useTranslation } from "react-i18next";

import { Badge } from "@/components/ui/badge";
import type { FileOut } from "@/api/types";

/** Shown when any of `files` is a print file that an AI tool made. */
export function AiSlicedChip({ files }: { files: FileOut[] }) {
  const { t } = useTranslation();
  if (!files.some((file) => file.format === "gcode_3mf" && file.source_meta?.ai_made)) return null;
  return (
    <Badge variant="outline" className="shrink-0 text-[10px]">
      {t("explorer.slicedByAi")}
    </Badge>
  );
}
