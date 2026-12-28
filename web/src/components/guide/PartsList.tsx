import { useEffect, useId, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { useTranslation } from "react-i18next";
import { DownloadIcon } from "lucide-react";

import { useGuideBuild } from "@/api/guideBuild";
import { useGuideProgress, useGuideTick } from "@/api/guides";
import type { GuideBuildItem, GuideOutline, GuideTickKind, HardwareOut, ModelDetail } from "@/api/types";
import { BuildBar } from "@/components/guide/BuildBar";
import { BuildCostBlock } from "@/components/guide/BuildCostBlock";
import { NamedPart } from "@/components/guide/naming";
import { partComponents, showInScroller, shownItems, stepsUsing } from "@/components/guide/guideParts";
import { InStock } from "@/components/inventory/hardware/InStock";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { useGuideState } from "@/components/model-detail/dock/viewerState";
import { ROW_LINE } from "@/components/ui/row-line";
import { drawnCad, fileUrl, withMaker } from "@/lib/hardware";
import { cn } from "@/lib/utils";

/** Header and rows share it; all three tables, so they line up. Narrower than
 * 42rem, the state has a line of its own under the row; the narrowest also
 * leave out a printed part's quantity, which "done/needed" says. */
const COLUMNS =
  "grid grid-cols-[1.5rem_minmax(0,1fr)_4.5rem] gap-x-2 @2xs:grid-cols-[1.5rem_minmax(0,1fr)_3.5rem_4.5rem] @2xl:grid-cols-[1.5rem_minmax(0,1fr)_4rem_4.5rem_15rem]";

function CadLink({ hardware, sourceId }: { hardware?: HardwareOut | null; sourceId?: number | null }) {
  const { t } = useTranslation();
  const cad = drawnCad(hardware, sourceId);
  if (!hardware || !cad) return null;
  return (
    <a href={fileUrl(hardware.id, cad.file_id)} download className="block w-fit text-primary underline">
      {t("hardwarePage.downloadCad")}
    </a>
  );
}

interface Row {
  id: string;
  name: string;
  detail: ReactNode;
  quantity?: string;
  /** A bought line's part of the build. */
  bought?: GuideBuildItem;
  /** Its unit, with the space before it. */
  unit?: string;
}

/** Printed parts, bought items and tools, ticked as gathered. A printed part
 * lights up in 3D and lists its steps; a part picked in 3D lights up its row. */
export function PartsList({
  model,
  guide,
  onStep,
}: {
  model: ModelDetail;
  guide: GuideOutline;
  onStep: (stepId: string) => void;
}) {
  const { t } = useTranslation();
  const { components, playback } = useGuideState();
  const progress = useGuideProgress(guide.revision_id);
  const build = useGuideBuild(model.id, guide.revision_id).data;
  const root = useRef<HTMLDivElement>(null);
  const tick = useGuideTick(guide.revision_id);
  const selected = useSyncExternalStore(playback.subscribe, () => playback.getSnapshot().selected);
  const [pickedId, setPickedId] = useState<string | null>(null);
  const [toBuyOnly, setToBuyOnly] = useState(false);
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
    if (openRow.current) showInScroller(openRow.current);
  }, [open?.id]);

  function choose(id: string) {
    const part = guide.parts.find((p) => p.id === id)!;
    const closing = open?.id === id;
    setPickedId(closing ? null : id);
    playback.select(closing ? [] : partComponents(part, components));
  }

  function show(kind: "part" | "item", id: string) {
    // The row may be filtered away.
    if (kind === "item") flushSync(() => setToBuyOnly(false));
    const row = root.current?.querySelector<HTMLElement>(`[data-row="${CSS.escape(`${kind}:${id}`)}"]`);
    if (!row) return;
    row.scrollIntoView({ block: "nearest" });
    row.focus({ preventScroll: true });
  }

  const shown = shownItems(guide);
  const buyId = useId();
  const bought = (id: string) => build?.items.find((b) => b.id === id);
  const copies = build?.copies ?? 1;
  const perCopy = (quantity: string) => (copies > 1 ? t("guideBuild.perCopy", { n: quantity }) : null);
  /** For all copies, once the build is read. */
  const amount = (needed: number | undefined, one: number) => Number((needed ?? one).toFixed(6));

  const stock = (item: GuideBuildItem, text: ReactNode) =>
    item.have_total !== null && (
      <InStock
        have={item.have}
        note={item.unknown_maker > 0 ? t("guideBuild.unknownMakerStock", { n: item.unknown_maker }) : undefined}
      >
        {text}
      </InStock>
    );
  const nothing = <span className="sr-only">{t("guideBuild.noBuy")}</span>;
  /** The column's number; a dash, read out in words, where none. */
  const toBuy = (item: GuideBuildItem, unit: string) =>
    item.to_buy > 0 ? (
      `${amount(item.to_buy, 0)}${unit}`
    ) : (
      <>
        <span aria-hidden>–</span>
        {nothing}
      </>
    );

  function table(kind: GuideTickKind, title: string, heading: string, rows: Row[], actions?: ReactNode, total = rows.length) {
    if (total === 0) return null;
    // The third column of the narrowest panels: a part's count, else the quantity.
    const quantityAt = kind === "part" ? "hidden text-right @2xs:block" : "text-right";
    const doneAt = kind === "part" ? "text-right" : "hidden text-right @2xs:block";
    // In the state's column, as narrow as the numbers before it and beside them.
    const buyAt = kind === "item" && "w-[4.5rem] text-right tabular-nums";
    return (
      <section className="min-w-0">
        <div className="mb-1 flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
          <h3 className="text-sm font-semibold">{title}</h3>
          {actions}
        </div>
        <div role="table" aria-label={title} className="text-sm">
          <div role="row" className={cn(COLUMNS, "border-b border-border px-1 pb-1 text-xs text-muted-foreground")}>
            <span role="columnheader" />
            <span role="columnheader">{heading}</span>
            <span role="columnheader" className={quantityAt}>{kind === "tool" ? "" : t("guidePage.qty")}</span>
            <span role="columnheader" className={doneAt}>{kind === "part" ? t("guideBuild.done") : kind === "item" ? t("guideBuild.inStock") : ""}</span>
            <span role="columnheader" className={cn("hidden @2xl:block", buyAt)}>{kind === "part" ? t("guideBuild.state") : kind === "item" ? t("guideBuild.toBuy") : ""}</span>
          </div>
          {rows.length === 0 && <p className="px-1 py-2 text-muted-foreground">{t("guideBuild.noBuy")}</p>}
          {rows.map((row) => {
            const isOpen = kind === "part" && open?.id === row.id;
            const steps = isOpen ? stepsUsing(guide, open, components) : [];
            const made = kind === "part" ? build?.parts.find((p) => p.id === row.id) : undefined;
            // Every piece not done yet, so the counts add up.
            const pending = (["printing", "queued", "missing"] as const).flatMap((key) =>
              made?.[key] ? [t(`guideBuild.states.${key}`, { n: made[key] })] : [],
            );
            const state = made ? pending.join(", ") || t("guideBuild.states.done") : "\u00a0";
            const text = (
              <>
                <span className="block">{row.name}</span>
                {row.detail && <span className="block text-xs text-muted-foreground">{row.detail}</span>}
              </>
            );
            return (
              // The line is on a square box of its own; only the focus ring is round.
              <div key={row.id} ref={isOpen ? openRow : undefined} className={ROW_LINE}>
                <div
                  data-row={`${kind}:${row.id}`}
                  tabIndex={-1}
                  className={cn("rounded-sm outline-none focus:ring-2 focus:ring-ring focus:ring-inset", isOpen && "bg-muted")}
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
                      ) : kind === "item" && shown.has(row.id) ? (
                        <span className="block py-1">
                          <NamedPart playback={playback} item={row.id} className={row.detail ? "min-h-8" : "min-h-11 items-center"}>
                            {row.name}
                          </NamedPart>
                          {row.detail && <span className="block text-xs text-muted-foreground">{row.detail}</span>}
                        </span>
                      ) : (
                        <span className="flex min-h-11 flex-col justify-center py-1">{text}</span>
                      )}
                    </span>
                    <span role="cell" className={cn(quantityAt, "tabular-nums")}>{row.quantity}</span>
                    <span role="cell" className={cn(doneAt, "tabular-nums")}>
                      {made && `${made.done}/${made.needed}`}
                      {row.bought && stock(row.bought, amount(row.bought.have_total ?? 0, 0))}
                    </span>
                    <span role="cell" className={cn("hidden truncate @2xl:block", buyAt)}>
                      {kind === "part" && state}
                      {row.bought && toBuy(row.bought, row.unit ?? "")}
                    </span>
                    {kind === "item" && (
                      // Kept while the build is read, so that nothing moves.
                      <span role="cell" className="col-start-2 -col-end-1 flex min-h-5 flex-wrap items-center gap-x-2 pb-1 text-xs font-medium @2xl:hidden">
                        {row.bought && (
                          <>
                            <span className="@2xs:hidden">
                              {stock(row.bought, t("guideBuild.nInStock", { n: amount(row.bought.have_total ?? 0, 0) }))}
                            </span>
                            {row.bought.to_buy > 0
                              ? t("guideBuild.buy", { n: `${amount(row.bought.to_buy, 0)}${row.unit ?? ""}` })
                              : nothing}
                          </>
                        )}
                      </span>
                    )}
                    {kind === "part" && (
                      // Two lines kept in the narrowest, where one may not do.
                      <span role="cell" className="col-start-2 -col-end-1 line-clamp-2 min-h-8 pb-1 text-xs font-medium @2xs:line-clamp-1 @2xs:min-h-4 @2xl:hidden">
                        {state}
                      </span>
                    )}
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
    <div ref={root} className="@container min-w-0 space-y-4">
      {guide.parts.length + guide.items.length > 0 && <BuildBar model={model} guide={guide} />}
      {table(
        "part",
        t("guidePage.printed"),
        t("guidePage.part"),
        guide.parts.map((p) => ({
          id: p.id,
          name: p.name,
          detail: [perCopy(String(p.quantity)), p.material, p.color, p.print_notes].filter(Boolean).join(" · "),
          quantity: String(amount(build?.parts.find((b) => b.id === p.id)?.needed, p.quantity)),
        })),
      )}
      {table(
        "item",
        t("guidePage.bought"),
        t("guidePage.item"),
        guide.items.filter((i) => !toBuyOnly || (bought(i.id)?.to_buy ?? 0) > 0).map((i) => {
          const unit = i.unit ? ` ${i.unit}` : "";
          const one = perCopy(`${i.quantity}${unit}`);
          return {
            id: i.id,
            name: withMaker(i.name ?? i.id, i.source),
            bought: bought(i.id),
            unit,
            detail: (one || i.details || i.notes || i.url || drawnCad(i.hardware, i.source_id)) && (
              <>
                {[one, i.details, i.notes].filter(Boolean).join(" · ")}
                <CadLink hardware={i.hardware} sourceId={i.source_id} />
                {i.url && (
                  <a href={i.url} target="_blank" rel="noreferrer" className="block break-all text-primary underline">
                    {i.url}
                  </a>
                )}
              </>
            ),
            quantity: `${amount(bought(i.id)?.needed, i.quantity)}${unit}`,
          };
        }),
        build && (
          <div className="flex items-center gap-2">
            <Label htmlFor={buyId} className="text-xs">{t("guideBuild.toBuyOnly")}</Label>
            <Switch id={buyId} checked={toBuyOnly} onCheckedChange={setToBuyOnly} />
            <Button asChild variant="outline" size="sm" className="w-[110px]">
              <a href={`/api/revisions/${guide.revision_id}/guide/build/to-buy.csv`} download>
                <DownloadIcon />
                {t("guideBuild.buyCsv")}
              </a>
            </Button>
          </div>
        ),
        guide.items.length,
      )}
      {table(
        "tool",
        t("guidePage.tools"),
        t("guidePage.tool"),
        guide.tools.map((tool) => ({ id: tool.id, name: tool.name, detail: tool.used_for })),
      )}
      {build && guide.parts.length + guide.items.length > 0 && <BuildCostBlock build={build} onShow={show} />}
    </div>
  );
}
