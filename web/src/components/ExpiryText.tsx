/** A key's expiry in words, the full date and time on hover and for screen readers. */
import { ClockIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useExpiry } from "@/hooks/useExpiry";
import { formatDate, formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";

export function ExpiryText({ expiresAt, period = false }: { expiresAt: string | null; period?: boolean }) {
  const { t } = useTranslation();
  const { kind, count } = useExpiry(expiresAt);
  const end = period ? "." : "";
  if (expiresAt === null) return <span>{t("keyExpiry.never") + end}</span>;
  const soon = kind === "days" || kind === "hours" || kind === "minutes";
  const text =
    kind === "days"
      ? t("keyExpiry.days", { count })
      : kind === "hours"
        ? t("keyExpiry.hours", { count })
        : kind === "minutes"
          ? t("keyExpiry.minutes", { count })
          : kind === "expired"
            ? t("keyExpiry.expired", { date: formatDate(expiresAt) })
            : t("keyExpiry.date", { date: formatDate(expiresAt) });
  const full = formatDateTime(expiresAt);
  return (
    <time
      dateTime={expiresAt}
      title={full}
      className={cn(soon && "text-warning", kind === "expired" && "text-destructive")}
    >
      {soon && <ClockIcon className="mr-1 inline size-3.5 align-[-2px]" aria-hidden />}
      {text + end}
      <span className="sr-only"> ({full})</span>
    </time>
  );
}
