import { useMemo, useSyncExternalStore, type ReactNode } from "react";
import { TriangleAlertIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { FileOut, GuideOutline, GuideStep } from "@/api/types";
import { MARKDOWN_CLASSNAME, renderMarkdown } from "@/lib/markdown";
import { cn } from "@/lib/utils";
import { GuidePhoto } from "@/components/guide/GuidePhoto";
import { shownItems, stepNeeds } from "@/components/guide/guideParts";
import { NamedPart } from "@/components/guide/naming";
import { naming } from "@/components/guide/namingProps";
import { ROW_LINE } from "@/components/ui/row-line";
import type { GuidePlayback } from "@/components/viewer/guide/playback";

/** Header and rows of the step's parts share it. */
const COLUMNS = "grid grid-cols-[minmax(0,1fr)_4rem] gap-2";

/** Follows playback by itself: only the rows it leaves and enters render. */
function ActionButton({
  playback,
  id,
  className,
  named,
  children,
}: {
  playback: GuidePlayback;
  id: string;
  /** The places it makes. */
  named: readonly string[];
  className: string;
  children: ReactNode;
}) {
  const current = useSyncExternalStore(playback.subscribe, () => playback.getSnapshot().actionId === id);
  return (
    <button
      type="button"
      aria-current={current ? "step" : undefined}
      onClick={() => playback.show(id, { only: true })}
      {...(named.length ? naming(playback, named) : {})}
      className={cn(className, "outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50", current && "bg-muted")}
    >
      {children}
    </button>
  );
}

/** One step: warnings, text, actions, what it needs, photos. */
export function StepDetails({
  guide,
  step,
  files,
  playback,
  large = false,
}: {
  guide: Pick<GuideOutline, "parts" | "items"> & Partial<Pick<GuideOutline, "sections">>;
  step: GuideStep;
  /** The version's files, for the photos. */
  files: FileOut[];
  /** Absent: there is nothing to play the actions on. */
  playback?: GuidePlayback;
  /** Touch-sized action rows (the full page). */
  large?: boolean;
}) {
  const { t } = useTranslation();
  const html = useMemo(() => (step.text ? renderMarkdown(step.text) : ""), [step.text]);
  const meta = [
    step.minutes != null && t("guidePage.minutes", { n: step.minutes }),
    step.difficulty && t(`guidePage.difficulty.${step.difficulty}`),
  ].filter(Boolean);
  const needs = stepNeeds(guide, step);
  const shown = shownItems(guide, step);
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
        <div className={MARKDOWN_CLASSNAME} dangerouslySetInnerHTML={{ __html: html }} />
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
                {playback ? (
                  <ActionButton
                    playback={playback}
                    id={action.id}
                    named={action.places?.map((p) => p.id) ?? []}
                    className={actionClass}
                  >
                    {body}
                  </ActionButton>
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
          {needs.map((need, i) => (
            <div role="row" key={`${need.key}:${i}`} className={cn(COLUMNS, ROW_LINE, "px-2 py-1.5")}>
              <span role="cell" className="min-w-0">
                {playback && need.item && shown.has(need.item) ? (
                  <NamedPart playback={playback} item={need.item}>
                    {need.name}
                  </NamedPart>
                ) : (
                  need.name
                )}
                {need.where && <span className="block text-muted-foreground">{need.where}</span>}
              </span>
              <span role="cell" className="text-right tabular-nums">{need.quantity}</span>
            </div>
          ))}
        </div>
      )}
      {step.photos.length > 0 && (
        <div className="grid grid-cols-2 gap-2">
          {step.photos.map((photo, i) => {
            const file = files.find((f) => f.rel_path === photo.path);
            return file ? <GuidePhoto key={`${i}:${photo.path}`} file={file} caption={photo.caption} /> : null;
          })}
        </div>
      )}
    </div>
  );
}
