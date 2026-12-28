import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { useGuideProgress, useGuideTick } from "@/api/guides";
import type { GuideOut, GuideTickKind } from "@/api/types";
import { partComponents, stepsUsing } from "@/components/guide/guideParts";
import { Checkbox } from "@/components/ui/checkbox";
import { useViewerState } from "@/components/model-detail/dock/viewerState";
import { cn } from "@/lib/utils";

/** Header and rows share it. */
const COLUMNS = "grid grid-cols-[1.5rem_minmax(0,1fr)_4rem] gap-2";

interface Row {
  id: string;
  name: string;
  detail: ReactNode;
  quantity?: string;
}

/** Printed parts, bought items and tools, ticked as gathered. A printed part
 * lights up in 3D and lists its steps; a part picked in 3D lights up its row. */
export function PartsList({ guide, onStep }: { guide: GuideOut; onStep: (stepId: string) => void }) {
  const { t } = useTranslation();
  const { assembly, playback } = useViewerState();
  const progress = useGuideProgress(guide.revision_id);
  const tick = useGuideTick(guide.revision_id);
  const { selected } = useSyncExternalStore(playback.subscribe, playback.getSnapshot);
  const components = assembly?.doc.components ?? [];
  const [pickedId, setPickedId] = useState<string | null>(null);
  const matches = guide.parts.filter((p) => partComponents(p, components).some((id) => selected.includes(id)));
  // Keeps the chosen row when two parts share a component, and shows one
  // without any 3D match.
  const picked = guide.parts.find((p) => p.id === pickedId);
  const open =
    picked && (matches.includes(picked) || (selected.length === 0 && partComponents(picked, components).length === 0))
      ? picked
      : matches[0];

  const openRow = useRef<HTMLDivElement>(null);
  useEffect(() => {
    openRow.current?.scrollIntoView?.({ block: "nearest" });
  }, [open?.id]);

  function choose(id: string) {
    const part = guide.parts.find((p) => p.id === id)!;
    const closing = open?.id === id;
    setPickedId(closing ? null : id);
    playback.select(closing ? [] : partComponents(part, components));
  }

  function table(kind: GuideTickKind, title: string, heading: string, rows: Row[]) {
    if (rows.length === 0) return null;
    return (
      <section className="min-w-0">
        <h3 className="mb-1 text-sm font-semibold">{title}</h3>
        <div role="table" aria-label={title} className="text-sm">
          <div role="row" className={cn(COLUMNS, "border-b border-border px-1 pb-1 text-xs text-muted-foreground")}>
            <span role="columnheader" />
            <span role="columnheader">{heading}</span>
            <span role="columnheader" className="text-right">{kind === "tool" ? "" : t("guidePage.qty")}</span>
          </div>
          {rows.map((row) => {
            const isOpen = kind === "part" && open?.id === row.id;
            const steps = isOpen ? stepsUsing(guide, open, components) : [];
            const text = (
              <>
                <span className="block">{row.name}</span>
                {row.detail && <span className="block text-xs text-muted-foreground">{row.detail}</span>}
              </>
            );
            return (
              <div
                key={row.id}
                ref={isOpen ? openRow : undefined}
                className={cn("rounded-sm border-b border-border/50 last:border-0", isOpen && "bg-muted")}
              >
                <div role="row" className={cn(COLUMNS, "items-center px-1")}>
                  <span role="cell" className="flex justify-center">
                    <Checkbox
                      aria-label={t("guidePage.gathered", { name: row.name })}
                      checked={progress.data?.[kind].includes(row.id) ?? false}
                      disabled={!progress.data}
                      onCheckedChange={(done) => tick.mutate({ kind, id: row.id, done: done === true })}
                    />
                  </span>
                  <span role="cell" className="min-w-0 break-words">
                    {kind === "part" ? (
                      <button
                        type="button"
                        aria-pressed={isOpen}
                        onClick={() => choose(row.id)}
                        className="block min-h-11 w-full rounded-sm py-1 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
                      >
                        {text}
                      </button>
                    ) : (
                      <span className="flex min-h-11 flex-col justify-center py-1">{text}</span>
                    )}
                  </span>
                  <span role="cell" className="text-right tabular-nums">{row.quantity}</span>
                </div>
                {steps.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1 pr-1 pb-2 pl-9 text-xs">
                    <span className="text-muted-foreground">{t("guidePage.usedIn")}</span>
                    {steps.map((step) => (
                      <button
                        key={step.id}
                        type="button"
                        onClick={() => onStep(step.id)}
                        className="min-h-7 max-w-full rounded-md border border-border bg-card px-2 text-left outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50"
                      >
                        {step.title}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </section>
    );
  }

  if (guide.parts.length + guide.items.length + guide.tools.length === 0) {
    return <p className="text-sm text-muted-foreground">{t("guidePage.noParts")}</p>;
  }

  return (
    <div className="min-w-0 space-y-4">
      {table(
        "part",
        t("guidePage.printed"),
        t("guidePage.part"),
        guide.parts.map((p) => ({
          id: p.id,
          name: p.name,
          detail: [p.material, p.color, p.print_notes].filter(Boolean).join(" · "),
          quantity: String(p.quantity),
        })),
      )}
      {table(
        "item",
        t("guidePage.bought"),
        t("guidePage.item"),
        guide.items.map((i) => ({
          id: i.id,
          name: i.name,
          detail: (i.details || i.notes || i.url) && (
            <>
              {[i.details, i.notes].filter(Boolean).join(" · ")}
              {i.url && (
                <a href={i.url} target="_blank" rel="noreferrer" className="block break-all text-primary underline">
                  {i.url}
                </a>
              )}
            </>
          ),
          quantity: `${i.quantity}${i.unit ? ` ${i.unit}` : ""}`,
        })),
      )}
      {table(
        "tool",
        t("guidePage.tools"),
        t("guidePage.tool"),
        guide.tools.map((tool) => ({ id: tool.id, name: tool.name, detail: tool.used_for })),
      )}
    </div>
  );
}
