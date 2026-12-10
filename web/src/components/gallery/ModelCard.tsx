import { useState } from "react";
import { Link, useNavigate } from "@tanstack/react-router";
import { useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { ClockIcon, ExternalLinkIcon, FileStackIcon, StarIcon, Trash2Icon, XIcon } from "lucide-react";

import { modelQueryOptions, usePatchModel } from "@/api/library";
import { TagChip } from "@/components/tags/TagChip";
import { tagRefsOf } from "@/components/tags/tagRefs";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { OpenInSlicerButton } from "@/components/model-detail/OpenInSlicerButton";
import { SendToPrinterButton } from "@/components/model-detail/SendToPrinterButton";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { OverflowMenu } from "@/components/ui/overflow-menu";
import { SpecRow, type SpecItem } from "@/components/ui/spec-row";
import { FormatIcon } from "@/components/FormatIcon";
import { FORMAT_LABELS } from "@/lib/formatMeta";
import { formatDate, humanizeDuration } from "@/lib/format";
import { tagColorClass } from "@/lib/tagColors";
import { siteLabel } from "@/lib/importSites";
import { cn } from "@/lib/utils";
import type { ModelSummary } from "@/api/types";

const VISIBLE_TAGS = 2;
const VISIBLE_FORMATS = 3;

/** `W × D × H mm`, one decimal each -- `null` when the model has no
 * current-revision bounding box yet. */
function formatDims(dims: number[] | null): string | null {
  if (!dims || dims.length < 3) return null;
  const [w, d, h] = dims;
  return `${w.toFixed(1)} × ${d.toFixed(1)} × ${h.toFixed(1)} mm`;
}

export function ModelCard({
  model,
  index,
  selected = false,
  active = false,
  onSelectChange,
  onModifiedClick,
  onOpen,
  onDelete,
}: {
  model: ModelSummary;
  /** This card's position in the gallery's flat item list -- used only for
   * ctrl/cmd/shift+click range selection; optional so the card still works
   * standalone (e.g. in tests) without select support. */
  index?: number;
  /** Selection is implicit (no separate select-mode toggle): the checkbox
   * always exists, shown on hover or once `selected`. */
  selected?: boolean;
  onSelectChange?: (id: number, next: boolean) => void;
  /** Ctrl/Cmd/Shift+click range/toggle select (R9-A item 6): fired instead
   * of navigating when the card's `<Link>` is clicked with a modifier held. */
  onModifiedClick?: (event: React.MouseEvent, index: number) => void;
  /** Single click opens the preview pane (the title becomes a button); double-click opens the
   * model page. Without it the title stays a plain link to the page. */
  onOpen?: (model: ModelSummary) => void;
  /** This card is the one shown in the preview pane. */
  active?: boolean;
  /** Single delete (undo toast); omit to hide the menu item. */
  onDelete?: (model: ModelSummary) => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [coverErrored, setCoverErrored] = useState(false);
  const [renderErrored, setRenderErrored] = useState(false);
  // R9-A item 1: the hover-render `<img>` only gets a `src` once the card's
  // actually been hovered -- until then it stays mounted (so the opacity
  // crossfade still works once it does) but src-less, so the browser never
  // fetches a render for a card the user hasn't shown any intent on.
  const [hovered, setHovered] = useState(false);
  const patchModel = usePatchModel(model.slug);
  const queryClient = useQueryClient();

  // R9-A item 4: warm the model detail query on hover/focus intent so the
  // click-through navigation renders instantly. A `staleTime` keeps it from
  // being refetched immediately on mount if the user does follow through.
  function onIntent() {
    setHovered(true);
    void queryClient.prefetchQuery({ ...modelQueryOptions(model.slug), staleTime: 30_000 });
  }
  const tagRefs = tagRefsOf(model);
  const visibleTags = tagRefs.slice(0, VISIBLE_TAGS);
  const overflowCount = tagRefs.length - visibleTags.length;
  const uniqueFormats = Array.from(new Set(model.formats));
  const visibleFormats = uniqueFormats.slice(0, VISIBLE_FORMATS);
  const formatOverflowCount = uniqueFormats.length - visibleFormats.length;
  const primaryFormat = model.formats[0];
  const dimsLabel = formatDims(model.dims_mm);
  const hasQuickActions = model.best_slicer_file !== null || model.printable_file !== null;
  const showCover = model.cover !== null && !coverErrored;
  // Photo-first cards, render on hover (feat/import-fidelity T4): `cover`
  // (now photo-first per T2) stays the card's resting image; a distinct
  // `render_url` -- the revision's own assembly-thumbnail render -- crossfades
  // in on hover as a second, absolutely-positioned <img> (CSS opacity only,
  // no JS hover-state) so there's no layout shift. Only rendered at all when
  // it would actually show something different from the resting cover.
  const showRenderHover =
    showCover && model.render_url !== null && model.render_url !== model.cover && !renderErrored;
  const needsReview = model.review_state === "adopted";

  // Datasheet spec row: only the fields the gallery summary actually carries
  // (filament colors/material live in per-blob plate metadata, off the gallery
  // hot path — those chips appear on the model detail + viewer instead).
  const specItems: Array<SpecItem | null> = [
    model.print_time_s !== null
      ? { icon: <ClockIcon />, label: humanizeDuration(model.print_time_s) }
      : null,
    model.has_sliced ? { label: "Sliced" } : null,
    model.file_count > 0
      ? {
          icon: <FileStackIcon />,
          label: t("modelCard.files", { count: model.file_count }),
        }
      : null,
  ];

  // R9-A item 6: a modified click selects instead of navigating. Any
  // modified click auto-enters select mode via the parent's handler.
  function onLinkClick(event: React.MouseEvent) {
    if (onModifiedClick && (event.shiftKey || event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      onModifiedClick(event, index ?? 0);
    }
  }

  // Whole-card navigation via a stretched link: the title is the only anchor
  // and its ::after covers the card; interactive controls are positioned
  // siblings above it (z-10), so none of them nest inside the `<a>`.
  return (
    <div
      className="group relative h-full"
      onPointerEnter={onIntent}
      onFocus={onIntent}
      onDoubleClick={
        onOpen
          ? (event) => {
              if ((event.target as Element).closest("button:not([data-card-main]), a, input, [role=checkbox], [role=menu]")) return;
              void navigate({ to: "/models/$slug", params: { slug: model.slug } });
            }
          : undefined
      }
    >
      <Card className={cn("h-full gap-3 overflow-hidden py-0 pb-4 transition-shadow hover:shadow-md", (selected || active) && "ring-2 ring-primary/70")}>
        <div className="relative aspect-[4/3] overflow-hidden bg-muted">
          {showCover ? (
            <>
              <img
                src={model.cover ?? undefined}
                alt={model.name}
                loading="lazy"
                decoding="async"
                fetchPriority="low"
                className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.04] motion-reduce:transition-none motion-reduce:group-hover:scale-100"
                onError={() => setCoverErrored(true)}
              />
              {showRenderHover && (
                <img
                  src={hovered ? (model.render_url ?? undefined) : undefined}
                  alt=""
                  aria-hidden="true"
                  data-testid="render-hover-img"
                  loading="lazy"
                  decoding="async"
                  fetchPriority="low"
                  className="absolute inset-0 h-full w-full object-cover opacity-0 transition-opacity duration-300 group-hover:opacity-100 motion-reduce:transition-none"
                  onError={() => setRenderErrored(true)}
                />
              )}
            </>
          ) : (
            <div
              className="flex h-full w-full flex-col items-center justify-center gap-2 text-muted-foreground"
              data-testid="format-thumb"
            >
              <FormatIcon format={primaryFormat} className="size-10" />
              <span className="text-xs font-semibold tracking-wide">
                {primaryFormat ? FORMAT_LABELS[primaryFormat] : "—"}
              </span>
            </div>
          )}
          <div className="pointer-events-none absolute top-2 left-2 z-10 flex flex-col items-start gap-1.5 [&>*]:pointer-events-auto">
            {/* Selection is implicit (no select-mode toggle): the checkbox
                is always mounted, just hidden until hover/focus or until
                the card is actually selected. Same `display: contents` +
                stop-propagation trick as the review-dismiss control below --
                the card body is a whole-surface `<Link>`, and Radix's
                checkbox click would otherwise bubble up and navigate away
                instead of toggling selection. */}
            <Checkbox
              checked={selected}
              onCheckedChange={(checked) => onSelectChange?.(model.id, checked === true)}
              aria-label={t("modelCard.select", { name: model.name })}
              className={cn(
                "bg-background/80 backdrop-blur-sm transition-opacity",
                selected ? "opacity-100" : "opacity-0 group-hover:opacity-100 group-focus-within:opacity-100",
              )}
            />
            {model.source_site && (
              <Badge variant="secondary" className="backdrop-blur-sm" data-testid="source-badge">
                {siteLabel(model.source_site)}
              </Badge>
            )}
          </div>
          <div className="pointer-events-none absolute top-2 right-2 z-10 flex flex-col items-end gap-1.5 [&>*]:pointer-events-auto">
            {needsReview && (
              <Badge variant="secondary" className="gap-1 pr-1 backdrop-blur-sm" data-testid="review-badge">
                {t("modelCard.needsReview")}
                <ConfirmDialog
                  trigger={
                    <button
                      type="button"
                      aria-label={t("modelCard.dismissReview")}
                      className="rounded-full hover:opacity-70"
                    >
                      <XIcon className="size-3" />
                    </button>
                  }
                  title={t("modelCard.clearReviewTitle")}
                  confirmLabel={t("modelCard.clear")}
                  onConfirm={() => patchModel.mutate({ review_state: null })}
                />
              </Badge>
            )}
            {/* A star is a deliberate, always-live action -- not gated
                behind edit mode like name/description/tags; a favorited star
                stays visible even when the card isn't hovered (it's state,
                not a hover affordance). */}
            <OverflowMenu
              ariaLabel={t("common.moreActionsFor", { name: model.name })}
              triggerClassName={cn("bg-background/80 backdrop-blur-sm transition-opacity", "opacity-0 group-hover:opacity-100 group-focus-within:opacity-100")}
              groups={[
                {
                  items: [
                    {
                      id: "page",
                      label: t("library.preview.openPage"),
                      icon: ExternalLinkIcon,
                      onSelect: () => void navigate({ to: "/models/$slug", params: { slug: model.slug } }),
                    },
                  ],
                },
                {
                  label: t("common.groupDanger"),
                  items: [{ id: "delete", label: t("common.delete"), icon: Trash2Icon, destructive: true, hidden: !onDelete, onSelect: () => onDelete?.(model) }],
                },
              ]}
            />
            <button
              type="button"
              aria-label={model.favorite ? t("modelCard.unfavorite") : t("modelCard.favorite")}
              aria-pressed={model.favorite}
              onClick={() => patchModel.mutate({ favorite: !model.favorite })}
              className="rounded-full bg-background/80 p-1 text-foreground backdrop-blur-sm transition-colors hover:text-warning"
            >
              <StarIcon className={model.favorite ? "size-4 fill-warning text-warning" : "size-4"} />
            </button>
          </div>
          {(dimsLabel !== null || hasQuickActions) && (
            <div
              className="pointer-events-none absolute inset-x-0 bottom-0 z-10 flex items-center justify-between gap-2 bg-gradient-to-t from-black/70 to-transparent px-2 py-1.5 opacity-0 transition-opacity duration-200 group-hover:opacity-100 group-focus-within:opacity-100"
              data-testid="hover-overlay"
            >
              {dimsLabel !== null ? (
                <span className="tabular-mono truncate text-xs text-white" title={dimsLabel}>{dimsLabel}</span>
              ) : (
                <span />
              )}
              {hasQuickActions && (
                <div className="pointer-events-auto flex items-center gap-1">
                  {model.best_slicer_file && (
                    <OpenInSlicerButton file={model.best_slicer_file} size="icon-sm" />
                  )}
                  {(model.printable_file ?? model.best_slicer_file) && (
                    <SendToPrinterButton file={(model.printable_file ?? model.best_slicer_file)!} />
                  )}
                </div>
              )}
            </div>
          )}
        </div>
        <CardContent className="flex flex-col gap-2 px-4">
          <div className="flex items-center gap-1.5">
            <h3 className="min-w-0 truncate text-sm font-medium" title={model.name}>
              {onOpen ? (
                <button
                  type="button"
                  data-card-main
                  onClick={(event) => {
                    if (onModifiedClick && (event.shiftKey || event.metaKey || event.ctrlKey)) onModifiedClick(event, index ?? 0);
                    else onOpen(model);
                  }}
                  className="max-w-full cursor-pointer truncate text-left outline-none after:absolute after:inset-0 after:z-0 after:rounded-xl focus-visible:after:ring-2 focus-visible:after:ring-ring"
                >
                  {model.name}
                </button>
              ) : (
                <Link
                  to="/models/$slug"
                  params={{ slug: model.slug }}
                  preload="intent"
                  onClick={onLinkClick}
                  className="outline-none after:absolute after:inset-0 after:z-0 after:rounded-xl focus-visible:after:ring-2 focus-visible:after:ring-ring"
                >
                  {model.name}
                </Link>
              )}
            </h3>
            {model.category && (
              <Badge variant="outline" className="shrink-0 gap-1">
                <span
                  aria-hidden="true"
                  className={cn("size-1.5 rounded-full", tagColorClass(model.category.color) ?? "bg-muted-foreground")}
                />
                {model.category.name}
              </Badge>
            )}
          </div>

          <SpecRow data-testid="model-spec" items={specItems} />

          {visibleTags.length > 0 && (
            <div className="flex min-h-5 flex-wrap gap-1">
              {visibleTags.map((tag) => (
                <TagChip key={tag.name} tag={tag} />
              ))}
              {overflowCount > 0 && <Badge variant="outline">+{overflowCount}</Badge>}
            </div>
          )}

          <div className="flex flex-wrap gap-1" data-testid="format-badges">
            {visibleFormats.map((format) => (
              <Badge key={format} variant="outline" className="gap-1">
                <FormatIcon format={format} className="size-3" />
                {FORMAT_LABELS[format]}
              </Badge>
            ))}
            {formatOverflowCount > 0 && <Badge variant="outline">+{formatOverflowCount}</Badge>}
          </div>

          <p className="text-xs text-muted-foreground">
            {t("modelCard.updated", { date: formatDate(model.updated_at) })}
          </p>
        </CardContent>
      </Card>
    </div>
  );
}
