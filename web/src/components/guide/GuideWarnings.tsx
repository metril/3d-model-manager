import { TriangleAlertIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { GuideOut } from "@/api/types";

/** The guide's likely mistakes, for people who can fix them. */
export function GuideWarnings({ guide }: { guide: GuideOut }) {
  const { t } = useTranslation();
  if (!guide.can_edit || guide.warnings.length === 0) return null;
  return (
    <section aria-label={t("guidePage.warnings")} className="rounded-md border border-border bg-muted/50 p-2">
      <h3 className="flex items-center gap-1.5 text-xs font-medium">
        <TriangleAlertIcon className="size-3.5 shrink-0" aria-hidden />
        {t("guidePage.warnings")}
      </h3>
      <ul className="mt-1 list-disc pl-5 text-xs break-words text-muted-foreground">
        {guide.warnings.map((warning, i) => (
          <li key={i}>{warning.message}</li>
        ))}
      </ul>
    </section>
  );
}
