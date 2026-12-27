import { useTranslation } from "react-i18next";

import { Badge } from "@/components/ui/badge";
import type { FileOut } from "@/api/types";

/** Shown for the print files among `files` that a tool made, saying how. */
export function AiSlicedChip({ files }: { files: FileOut[] }) {
  const { t } = useTranslation();
  const made = files.filter((file) => file.format === "gcode_3mf").map((file) => file.source_meta?.ai_made);
  const labels = [
    made.includes("slice") && t("explorer.slicedByAi"),
    made.some((how) => how && how !== "slice") && t("explorer.uploadedByTool"),
  ].filter((label): label is string => !!label);
  return labels.map((label) => (
    <Badge key={label} variant="outline" className="shrink-0 text-[10px]">
      {label}
    </Badge>
  ));
}
