/** One step on paper: title, warnings, what it needs, text, then its actions
 * with their pictures, three across. */
import { memo, useMemo } from "react";
import { TriangleAlertIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { FileOut, GuideOutline, GuideStepFull } from "@/api/types";
import { stepNeeds } from "@/components/guide/guideParts";
import { MARKDOWN_CLASSNAME, renderMarkdown } from "@/lib/markdown";
import { cn } from "@/lib/utils";
import { PrintPhoto, StepPicture } from "./media";

const PER_ROW = 3;
const ROW = "grid grid-cols-1 gap-3 sm:grid-cols-3 print:grid-cols-3 break-inside-avoid";

function rows<T>(all: T[]): T[][] {
  return Array.from({ length: Math.ceil(all.length / PER_ROW) }, (_, i) => all.slice(i * PER_ROW, (i + 1) * PER_ROW));
}

export const PrintStep = memo(function PrintStep({
  guide,
  step,
  number,
  section,
  files,
}: {
  guide: GuideOutline;
  step: GuideStepFull;
  number: number;
  /** Given to a section's first step, so the heading never parts from it. */
  section?: string;
  files: FileOut[];
}) {
  const { t } = useTranslation();
  const html = useMemo(() => (step.text ? renderMarkdown(step.text) : ""), [step.text]);
  const meta = [
    step.minutes != null && t("guidePage.minutes", { n: step.minutes }),
    step.difficulty && t(`guidePage.difficulty.${step.difficulty}`),
  ].filter(Boolean);
  const needs = stepNeeds(guide, step);
  const actions = step.actions.map((action, i) => ({ action, n: i + 1 }));
  const photos = step.photos.flatMap((photo) => {
    const file = files.find((f) => f.rel_path === photo.path);
    return file ? [{ ...photo, file }] : [];
  });
  const actionRow = (row: (typeof actions)[number][]) => (
    <ol key={row[0].n} className={ROW}>
      {row.map(({ action, n }) => (
        <li key={action.id} className="min-w-0 space-y-1">
          <StepPicture
            url={`/api/revisions/${guide.revision_id}/guide/actions/${encodeURIComponent(action.id)}/image`}
            alt={action.text || step.title}
          />
          <p className="flex gap-1.5">
            <span className="shrink-0 text-muted-foreground tabular-nums">{n}.</span>
            <span className="min-w-0">{action.text}</span>
          </p>
        </li>
      ))}
    </ol>
  );
  const [first, ...rest] = rows(actions);

  return (
    // Moved whole to the next page when it fits one; else it breaks between rows.
    <article className="guide-print-step break-inside-avoid space-y-2 border-t border-border pt-3 text-sm break-words">
      <div className="break-inside-avoid space-y-2">
        {section && <h2 className="text-lg font-semibold">{section}</h2>}
        <div className="flex items-baseline gap-3">
          <h3 className="min-w-0 flex-1 text-base font-semibold">
            {number}. {step.title}
          </h3>
          <span className="shrink-0 text-xs text-muted-foreground">{meta.join(" · ")}</span>
        </div>
        {step.warnings.map((warning, i) => (
          <p key={i} className="flex items-start gap-2 rounded-md border border-destructive p-2 text-destructive">
            <TriangleAlertIcon className="mt-0.5 size-4 shrink-0" aria-hidden />
            <span className="min-w-0">{warning}</span>
          </p>
        ))}
        {needs.length > 0 && (
          <ul aria-label={t("guidePage.forStep")} className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
            {needs.map((need, i) => (
              <li key={`${need.key}:${i}`}>
                <span className="font-semibold tabular-nums">{need.quantity} ×</span> {need.name}
                {need.where && <span className="text-muted-foreground"> ({need.where})</span>}
              </li>
            ))}
          </ul>
        )}
        {step.text && <div className={MARKDOWN_CLASSNAME} dangerouslySetInnerHTML={{ __html: html }} />}
        {first && actionRow(first)}
      </div>
      {rest.map(actionRow)}
      {rows(photos).map((row, i) => (
        <div key={i} className={cn(ROW, "items-start")}>
          {row.map((photo, k) => (
            <PrintPhoto
              // One picture may be listed twice.
              key={`${k}:${photo.path}`}
              id={`${step.id}:${step.version}:${i}.${k}:${photo.path}`}
              file={photo.file}
              caption={photo.caption}
            />
          ))}
        </div>
      ))}
    </article>
  );
});
