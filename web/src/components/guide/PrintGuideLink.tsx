/** Opens the guide's printable page. */
import { Link } from "@tanstack/react-router";
import { PrinterIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";

export function PrintGuideLink({ slug, large = false }: { slug: string; large?: boolean }) {
  const { t } = useTranslation();
  return (
    <Button asChild variant="outline" size={large ? "default" : "sm"} className={large ? "h-10" : undefined}>
      <Link to="/models/$slug/guide/print" params={{ slug }} aria-label={t("guidePrint.print")}>
        <PrinterIcon />
        <span className={large ? "max-sm:hidden" : "sr-only"}>{t("guidePrint.print")}</span>
      </Link>
    </Button>
  );
}
