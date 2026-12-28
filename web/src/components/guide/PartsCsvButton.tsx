/** The guide's parts list as a spreadsheet file. */
import { DownloadIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function PartsCsvButton({ revisionId, className }: { revisionId: number; className?: string }) {
  const { t } = useTranslation();
  return (
    <Button asChild variant="outline" size="sm" className={cn("w-[110px]", className)}>
      <a href={`/api/revisions/${revisionId}/guide/parts.csv`} download>
        <DownloadIcon />
        {t("guidePage.csv")}
      </a>
    </Button>
  );
}
