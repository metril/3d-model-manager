import { ChevronLeftIcon, ChevronRightIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { nativeSelectClass } from "@/components/ui/native-select";
import { viewSteps } from "@/components/viewer/assembly/assemblyMath";
import type { AssemblyViewState, ComponentBadge } from "@/components/viewer/assembly/useAssemblyView";
import { cn } from "@/lib/utils";

const BADGES: readonly ComponentBadge[] = ["missing", "changed", "pending", "failed"];

/** View, explode slider, step-through and one line of part problems. Every
 * piece keeps its size, so switching view or step moves nothing. */
export function AssemblyControls({ state }: { state: AssemblyViewState }) {
  const { t } = useTranslation();
  const { doc, view, steps, step, explode } = state;
  const hasMoves = doc.views.some((v) => v.moves.length > 0);
  const hasSteps = doc.views.some((v) => viewSteps(v).length > 0);
  const counts = BADGES.map((badge) => ({
    badge,
    count: [...state.badges.values()].filter((b) => b === badge).length,
  })).filter((c) => c.count > 0);
  if (!view && counts.length === 0) return null;

  const at = step === null ? -1 : steps.indexOf(step);
  const percent = Math.round(explode * 100);

  return (
    <div
      data-testid="assembly-controls"
      className="pointer-events-auto flex max-w-full flex-wrap items-center justify-center gap-x-3 gap-y-1 rounded-lg border border-border bg-card/95 px-2 py-1 text-xs shadow-sm backdrop-blur-sm"
      onKeyDown={(event) => event.stopPropagation()}
    >
      {doc.views.length > 1 ? (
        <select
          aria-label={t("viewer.assembly.view")}
          className={cn(nativeSelectClass, "h-7 w-36 px-1 text-xs max-sm:w-28")}
          value={view?.id}
          onChange={(event) => state.setViewId(event.target.value)}
        >
          {doc.views.map((v) => (
            <option key={v.id} value={v.id}>
              {v.name}
            </option>
          ))}
        </select>
      ) : (
        view && (
          <span className="max-w-36 truncate font-medium" title={view.name}>
            {view.name}
          </span>
        )
      )}
      {hasMoves && (
        <div className={cn("flex items-center gap-2", !view?.moves.length && "invisible")}>
          <input
            type="range"
            min={0}
            max={100}
            step={1}
            aria-label={t("viewer.assembly.explode")}
            value={percent}
            onChange={(event) => state.setExplode(Number(event.target.value) / 100)}
            className="w-28 max-sm:w-20"
          />
          <span className="w-9 text-right tabular-nums text-muted-foreground">{percent}%</span>
        </div>
      )}
      {hasSteps && (
        <div className={cn("flex items-center gap-1", steps.length === 0 && "invisible")}>
          <Button
            type="button"
            variant="outline"
            size="icon-sm"
            aria-label={t("viewer.assembly.previous")}
            disabled={at <= 0}
            onClick={() => state.setStep(steps[at - 1])}
          >
            <ChevronLeftIcon />
          </Button>
          <span className="w-20 text-center tabular-nums" aria-live="polite">
            {at < 0 ? t("viewer.assembly.allSteps") : t("viewer.assembly.step", { n: at + 1, total: steps.length })}
          </span>
          <Button
            type="button"
            variant="outline"
            size="icon-sm"
            aria-label={t("viewer.assembly.next")}
            disabled={at >= steps.length - 1}
            onClick={() => state.setStep(steps[at + 1])}
          >
            <ChevronRightIcon />
          </Button>
          <Button
            type="button"
            variant={step === null ? "secondary" : "outline"}
            size="sm"
            aria-pressed={step === null}
            onClick={() => state.setStep(null)}
          >
            {t("viewer.assembly.all")}
          </Button>
        </div>
      )}
      {counts.length > 0 && (
        <span role="status" className="text-muted-foreground">
          {counts.map((c) => t(`viewer.assembly.count.${c.badge}`, { count: c.count })).join(" · ")}
        </span>
      )}
    </div>
  );
}
