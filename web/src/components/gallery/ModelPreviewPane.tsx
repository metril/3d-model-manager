import { useMemo, useState, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { ExternalLinkIcon, StarIcon, XIcon } from "lucide-react";

import { useModel, usePatchModel } from "@/api/library";
import { isOrcaSlicerOpenable } from "@/api/orcaslicer";
import { useSetEntityTags } from "@/api/tags";
import type { BlobFormat, ModelSummary } from "@/api/types";
import { FormatIcon } from "@/components/FormatIcon";
import { CategoryPicker } from "@/components/gallery/CategoryPicker";
import { OpenInSlicerButton } from "@/components/model-detail/OpenInSlicerButton";
import { SendToPrinterButton } from "@/components/model-detail/SendToPrinterButton";
import { OrcaSlicerSplitButton, SlicerButtonPlaceholder } from "@/components/orcaslicer/OrcaSlicerSplitButton";
import { useBuiltinSlicer } from "@/components/orcaslicer/useBuiltinSlicer";
import { TagChip } from "@/components/tags/TagChip";
import { TagPicker } from "@/components/tags/TagPicker";
import { tagRefsOf } from "@/components/tags/tagRefs";
import { Button } from "@/components/ui/button";
import { formatDate, humanizeDuration } from "@/lib/format";
import { FORMAT_LABELS } from "@/lib/formatMeta";
import { siteLabel } from "@/lib/importSites";
import { byPickOrder, pickBestSlicerFile } from "@/lib/slicers";

function Kv({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-1 text-[13px]">
      <dt className="shrink-0 text-muted-foreground">{label}</dt>
      <dd className="min-w-0 truncate text-right">{children}</dd>
    </div>
  );
}

/** Right-hand quick look for a library model: cover, provenance, file formats, print stats and
 * inline edits (tags, category, favourite) with the Print / Slice / OrcaSlicer / Open page
 * actions. Fields come from the gallery summary plus the (cached) model detail query. */
export function ModelPreviewPane({ model, onClose }: { model: ModelSummary; onClose: () => void }) {
  const { t } = useTranslation();
  const { data: detail, isPending: detailPending } = useModel(model.slug);
  const patch = usePatchModel(model.slug);
  const setTags = useSetEntityTags();
  const [coverErrored, setCoverErrored] = useState(false);

  const files = useMemo(() => detail?.current_revision?.files ?? [], [detail]);
  const formatCounts = useMemo(() => {
    const counts = new Map<BlobFormat, number>();
    for (const file of files) counts.set(file.format, (counts.get(file.format) ?? 0) + 1);
    return [...counts.entries()];
  }, [files]);
  // Print facts come from the first file that carries them (a sliced 3MF / gcode).
  const slicedMeta = files.find((f) => f.meta && (f.meta.filament_g !== null || f.meta.print_time_s !== null))?.meta ?? null;
  const plateCount = files.reduce((max, f) => Math.max(max, f.meta?.plate_count ?? 0), 0);
  const printSeconds = model.print_time_s ?? slicedMeta?.print_time_s ?? null;
  const grams = slicedMeta?.filament_g ?? null;

  const slicerFile = pickBestSlicerFile(files) ?? model.best_slicer_file ?? undefined;
  const printFile = model.printable_file ?? model.best_slicer_file ?? undefined;
  const orcaFile = [...files].sort(byPickOrder).find((f) => f.verified_at && isOrcaSlicerOpenable(f));
  const slicerButton = useBuiltinSlicer(orcaFile, detailPending);
  const tags = tagRefsOf(detail ?? model);
  const category = detail?.category ?? model.category ?? null;
  const showCover = model.cover !== null && !coverErrored;
  const creator = detail?.source_author ?? null;
  const setTagRefs = (refs: typeof tags) => setTags.mutate({ target: { kind: "model", id: model.id }, refs });

  return (
    <aside aria-label={t("library.preview.label")} data-testid="library-preview" className="flex h-full min-h-0 w-full flex-col overflow-hidden rounded-lg border bg-card">
      <header className="flex items-start justify-between gap-2 border-b px-3 py-2">
        <h2 className="min-w-0 truncate text-sm font-semibold" title={model.name}>
          {model.name}
        </h2>
        <Button type="button" size="icon-sm" variant="ghost" aria-label={t("library.preview.close")} onClick={onClose}>
          <XIcon className="size-4" />
        </Button>
      </header>
      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3">
        <div className="aspect-[4/3] overflow-hidden rounded-md bg-muted">
          {showCover ? (
            <img src={model.cover ?? undefined} alt={model.name} className="size-full object-cover" onError={() => setCoverErrored(true)} />
          ) : (
            <div className="flex size-full items-center justify-center text-muted-foreground">
              <FormatIcon format={model.formats[0]} className="size-10" />
            </div>
          )}
        </div>

        <dl className="divide-y divide-border/50">
          {model.source_site ? (
            <Kv label={t("library.preview.source")}>
              {detail?.source_url ? (
                <a href={detail.source_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-primary hover:underline">
                  {siteLabel(model.source_site)}
                  <ExternalLinkIcon className="size-3" />
                </a>
              ) : (
                siteLabel(model.source_site)
              )}
            </Kv>
          ) : null}
          {creator ? <Kv label={t("library.preview.creator")}>{creator}</Kv> : null}
          <Kv label={t("library.preview.files")}>
            {formatCounts.length > 0
              ? formatCounts.map(([format, count]) => `${FORMAT_LABELS[format]} ×${count}`).join(", ")
              : t("modelCard.files", { count: model.file_count })}
          </Kv>
          {plateCount > 0 ? <Kv label={t("library.preview.plates")}>{plateCount}</Kv> : null}
          {printSeconds !== null ? <Kv label={t("library.preview.time")}>{humanizeDuration(printSeconds)}</Kv> : null}
          {grams !== null ? <Kv label={t("library.preview.filament")}>{`${Math.round(grams)} g`}</Kv> : null}
          {detail ? (
            <>
              <Kv label={t("library.preview.printCount")}>{detail.print_count}</Kv>
              <Kv label={t("library.preview.lastPrinted")}>
                {detail.last_printed_at ? formatDate(detail.last_printed_at) : t("library.preview.never")}
              </Kv>
            </>
          ) : null}
          <Kv label={t("library.preview.updated")}>{formatDate(model.updated_at)}</Kv>
        </dl>

        <section aria-label={t("library.tags")} className="space-y-1.5">
          <h3 className="text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">{t("library.tags")}</h3>
          <div className="flex flex-wrap items-center gap-1">
            {tags.map((tag) => (
              <TagChip key={tag.id} tag={tag} onRemove={() => setTagRefs(tags.filter((x) => x.id !== tag.id))} />
            ))}
            <TagPicker value={tags} onChange={setTagRefs} />
          </div>
        </section>

        <section className="space-y-1.5">
          <h3 className="text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">{t("library.preview.category")}</h3>
          <CategoryPicker value={category?.id ?? null} onChange={(id) => patch.mutate({ category_id: id })} />
        </section>
      </div>

      <footer className="flex flex-wrap items-center gap-1.5 border-t p-2">
        <Button
          type="button"
          size="icon"
          variant="outline"
          aria-pressed={model.favorite}
          aria-label={model.favorite ? t("modelCard.unfavorite") : t("modelCard.favorite")}
          onClick={() => patch.mutate({ favorite: !model.favorite })}
        >
          <StarIcon className={model.favorite ? "size-4 fill-warning text-warning" : "size-4"} />
        </Button>
        {printFile ? <SendToPrinterButton file={printFile} size="icon" variant="outline" /> : null}
        {slicerButton === "builtin" ? (
          <OrcaSlicerSplitButton file={orcaFile!} desktopFile={slicerFile} slug={model.slug} showLabel />
        ) : slicerButton === "pending" ? (
          slicerFile || orcaFile ? <SlicerButtonPlaceholder /> : null
        ) : slicerFile ? (
          <OpenInSlicerButton file={slicerFile} size="default" />
        ) : null}
        <Button asChild className="ml-auto">
          <Link to="/models/$slug" params={{ slug: model.slug }}>
            {t("library.preview.openPage")}
          </Link>
        </Button>
      </footer>
    </aside>
  );
}
