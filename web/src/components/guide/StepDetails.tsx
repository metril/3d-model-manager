import { TriangleAlertIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { FileOut, GuideOut, GuideStep } from "@/api/types";
import { MARKDOWN_CLASSNAME, renderMarkdown } from "@/lib/markdown";
import { cn } from "@/lib/utils";

/** Header and rows of the step's parts share it. */
const COLUMNS = "grid grid-cols-[minmax(0,1fr)_4rem] gap-2";

/** One step: warnings, text, actions, what it needs, photos. */
export function StepDetails({
  guide,
  step,
  files,
  actionId,
  onAction,
  large = false,
}: {
  guide: GuideOut;
  step: GuideStep;
  /** The version's files, for the photos. */
  files: FileOut[];
  actionId?: string | null;
  /** Absent: there is nothing to play them on. */
  onAction?: (id: string) => void;
  /** Touch-sized action rows (the full page). */
  large?: boolean;
}) {
  const { t } = useTranslation();
  const meta = [
    step.minutes != null && t("guidePage.minutes", { n: step.minutes }),
    step.difficulty && t(`guidePage.difficulty.${step.difficulty}`),
  ].filter(Boolean);
  const needs = [
    ...step.parts.map((p) => ({
      key: `p:${p.part}`,
      name: guide.parts.find((x) => x.id === p.part)?.name ?? p.part,
      quantity: String(p.quantity),
      where: null as string | null | undefined,
    })),
    ...step.hardware.map((h) => {
      const item = guide.items.find((x) => x.id === h.item);
      return {
        key: `h:${h.item}:${h.where ?? ""}`,
        name: item?.name ?? h.item,
        quantity: `${h.quantity}${item?.unit ? ` ${item.unit}` : ""}`,
        where: h.where,
      };
    }),
  ];
  const actionClass = cn(
    "flex w-full items-start gap-2 rounded-md px-2 text-left",
    large ? "min-h-11 py-2.5" : "min-h-8 py-1.5",
  );

  return (
    <div className="min-w-0 space-y-3 text-sm break-words">
      {meta.length > 0 && <p className="text-xs text-muted-foreground">{meta.join(" · ")}</p>}
      {step.warnings.map((warning, i) => (
        <p key={i} className="flex items-start gap-2 rounded-md bg-destructive/10 p-2 text-destructive">
          <TriangleAlertIcon className="mt-0.5 size-4 shrink-0" aria-hidden />
          <span className="min-w-0">{warning}</span>
        </p>
      ))}
      {step.text && (
        <div className={MARKDOWN_CLASSNAME} dangerouslySetInnerHTML={{ __html: renderMarkdown(step.text) }} />
      )}
      {step.actions.length > 0 && (
        <ol className="space-y-0.5">
          {step.actions.map((action, i) => {
            const body = (
              <>
                <span className="w-5 shrink-0 text-right text-muted-foreground tabular-nums">{i + 1}.</span>
                <span className="min-w-0 flex-1">{action.text}</span>
              </>
            );
            return (
              <li key={action.id}>
                {onAction ? (
                  <button
                    type="button"
                    aria-current={action.id === actionId ? "step" : undefined}
                    onClick={() => onAction(action.id)}
                    className={cn(
                      actionClass,
                      "outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50",
                      action.id === actionId && "bg-muted",
                    )}
                  >
                    {body}
                  </button>
                ) : (
                  <div className={actionClass}>{body}</div>
                )}
              </li>
            );
          })}
        </ol>
      )}
      {needs.length > 0 && (
        <div role="table" aria-label={t("guidePage.forStep")} className="text-xs">
          <div role="row" className={cn(COLUMNS, "border-b border-border px-2 pb-1 text-muted-foreground")}>
            <span role="columnheader">{t("guidePage.forStep")}</span>
            <span role="columnheader" className="text-right">{t("guidePage.qty")}</span>
          </div>
          {needs.map((need) => (
            <div role="row" key={need.key} className={cn(COLUMNS, "border-b border-border/50 px-2 py-1.5 last:border-0")}>
              <span role="cell" className="min-w-0">
                {need.name}
                {need.where && <span className="block text-muted-foreground">{need.where}</span>}
              </span>
              <span role="cell" className="text-right tabular-nums">{need.quantity}</span>
            </div>
          ))}
        </div>
      )}
      {step.photos.length > 0 && (
        <div className="grid grid-cols-2 gap-2">
          {step.photos.map((photo) => {
            const file = files.find((f) => f.rel_path === photo.path);
            if (!file) return null;
            const src = `/api/files/${file.id}/download?inline=1`;
            return (
              <figure key={photo.path} className="min-w-0">
                <a href={src} target="_blank" rel="noreferrer">
                  <img
                    src={src}
                    alt={photo.caption || t("guidePage.photo")}
                    loading="lazy"
                    className="aspect-4/3 w-full rounded-md border border-border object-cover"
                  />
                </a>
                {photo.caption && <figcaption className="mt-1 text-xs text-muted-foreground">{photo.caption}</figcaption>}
              </figure>
            );
          })}
        </div>
      )}
    </div>
  );
}
