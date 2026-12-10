import { useState, type MouseEvent } from "react";
import { useNavigate } from "@tanstack/react-router";
import { useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { ExternalLinkIcon, StarIcon, Trash2Icon } from "lucide-react";

import { modelQueryOptions, usePatchModel } from "@/api/library";
import type { ModelSummary } from "@/api/types";
import { FormatIcon } from "@/components/FormatIcon";
import { OpenInSlicerButton } from "@/components/model-detail/OpenInSlicerButton";
import { SendToPrinterButton } from "@/components/model-detail/SendToPrinterButton";
import { tagRefsOf } from "@/components/tags/tagRefs";
import { Checkbox } from "@/components/ui/checkbox";
import { DenseRow } from "@/components/ui/dense-row";
import { OverflowMenu } from "@/components/ui/overflow-menu";
import { formatDate, humanizeDuration } from "@/lib/format";
import { FORMAT_LABELS } from "@/lib/formatMeta";
import { tagColorClass } from "@/lib/tagColors";
import { cn } from "@/lib/utils";

const VISIBLE_TAGS = 2;
/** Interactive descendants that handle their own clicks (the name button opts back in). */
const OWN_CLICK = "button:not([data-row-main]), a, input, [role=checkbox], [role=menu]";

/** List-view row: a `DenseRow` (render inside a `ul` under an `@container/files` ancestor) with a
 * hover-revealed checkbox and actions, a kebab, and columns that drop out as the list narrows.
 * Clicking the row opens the preview pane (`onOpen`); double-click opens the model page;
 * ctrl/cmd/shift+click selects. */
export function ModelRow({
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
  /** Position in the gallery's flat item list -- range selection, same contract as `ModelCard`. */
  index?: number;
  selected?: boolean;
  /** This row is the one shown in the preview pane. */
  active?: boolean;
  onSelectChange?: (id: number, next: boolean) => void;
  onModifiedClick?: (event: MouseEvent, index: number) => void;
  onOpen?: (model: ModelSummary) => void;
  /** Single delete (undo toast); omit to hide the menu item. */
  onDelete?: (model: ModelSummary) => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [coverErrored, setCoverErrored] = useState(false);
  const patchModel = usePatchModel(model.slug);
  const queryClient = useQueryClient();

  function onIntent() {
    void queryClient.prefetchQuery({ ...modelQueryOptions(model.slug), staleTime: 30_000 });
  }
  function openPage() {
    void navigate({ to: "/models/$slug", params: { slug: model.slug } });
  }

  const tagRefs = tagRefsOf(model);
  const visibleTags = tagRefs.slice(0, VISIBLE_TAGS);
  const overflowCount = tagRefs.length - visibleTags.length;
  const uniqueFormats = Array.from(new Set(model.formats));
  const primaryFormat = model.formats[0];
  const showCover = model.cover !== null && !coverErrored;

  function ownTarget(event: MouseEvent<HTMLElement>): boolean {
    const target = event.target as Element;
    // React bubbles portalled menu clicks through the tree; only handle our own DOM.
    return !event.currentTarget.contains(target) || target.closest(OWN_CLICK) !== null;
  }
  function onRowClick(event: MouseEvent<HTMLLIElement>) {
    if (ownTarget(event)) return;
    if (onModifiedClick && (event.shiftKey || event.metaKey || event.ctrlKey)) {
      onModifiedClick(event, index ?? 0);
      return;
    }
    onOpen?.(model);
  }
  function onRowDoubleClick(event: MouseEvent<HTMLLIElement>) {
    if (ownTarget(event)) return;
    openPage();
  }

  return (
    <DenseRow
      selected={selected}
      className={cn(active && !selected && "bg-primary/5 shadow-[inset_2px_0_0_0_var(--color-primary)]")}
      liProps={{
        onClick: onRowClick,
        onDoubleClick: onRowDoubleClick,
        onPointerEnter: onIntent,
        onFocus: onIntent,
        "aria-current": active ? "true" : undefined,
      }}
      leading={
        <Checkbox
          checked={selected}
          onCheckedChange={(checked) => onSelectChange?.(model.id, checked === true)}
          aria-label={t("modelCard.select", { name: model.name })}
        />
      }
      thumb={
        showCover ? (
          <img
            src={model.cover ?? undefined}
            alt=""
            loading="lazy"
            decoding="async"
            fetchPriority="low"
            className="size-full object-cover"
            onError={() => setCoverErrored(true)}
          />
        ) : (
          <div className="flex size-full items-center justify-center bg-muted text-muted-foreground" data-testid="format-thumb">
            <FormatIcon format={primaryFormat} className="size-4" />
          </div>
        )
      }
      name={
        <button
          type="button"
          data-row-main
          className="max-w-full min-w-0 cursor-pointer truncate text-left font-sans text-sm font-medium outline-none hover:text-primary focus-visible:text-primary"
          onClick={(event) => {
            // The row handler already runs for this click (it bubbles); stop a double fire.
            event.stopPropagation();
            if (onModifiedClick && (event.shiftKey || event.metaKey || event.ctrlKey)) onModifiedClick(event, index ?? 0);
            else onOpen?.(model);
          }}
        >
          {model.name}
        </button>
      }
      nameTitle={model.name}
      meta={
        // Hidden in a narrow list (e.g. with the preview pane open) so the name keeps its room.
        <span className="hidden min-w-0 items-center gap-1.5 @2xl/files:flex">
          {model.favorite ? <StarIcon className="size-3 shrink-0 fill-warning text-warning" aria-hidden="true" /> : null}
          {model.category ? (
            <span className="flex shrink-0 items-center gap-1">
              <span aria-hidden="true" className={cn("size-1.5 rounded-full", tagColorClass(model.category.color) ?? "bg-muted-foreground")} />
              {model.category.name}
            </span>
          ) : null}
          {tagRefs.length > 0 ? (
            <span className="truncate" title={tagRefs.map((tag) => tag.name).join(", ")}>
              {visibleTags.map((tag) => tag.name).join(", ")}
              {overflowCount > 0 ? ` +${overflowCount}` : ""}
            </span>
          ) : null}
          {uniqueFormats.map((format) => (
            <span key={format} className="font-mono uppercase">
              {FORMAT_LABELS[format] ?? format}
            </span>
          ))}
        </span>
      }
      columns={[
        { key: "files", node: <span data-testid="model-row-meta">{t("modelCard.files", { count: model.file_count })}</span>, from: "sm", className: "w-16" },
        { key: "time", node: model.print_time_s !== null ? humanizeDuration(model.print_time_s) : "", from: "lg", className: "w-20" },
        { key: "updated", node: <span title={t("modelCard.updated", { date: formatDate(model.updated_at) })}>{formatDate(model.updated_at)}</span>, from: "md", className: "w-24" },
      ]}
      hoverActions={
        <>
          <button
            type="button"
            aria-label={model.favorite ? t("modelCard.unfavorite") : t("modelCard.favorite")}
            aria-pressed={model.favorite}
            onClick={() => patchModel.mutate({ favorite: !model.favorite })}
            className="rounded-full p-1 transition-colors hover:text-warning"
          >
            <StarIcon className={model.favorite ? "size-4 fill-warning text-warning" : "size-4"} />
          </button>
          {model.best_slicer_file ? <OpenInSlicerButton file={model.best_slicer_file} size="icon-sm" /> : null}
          {(model.printable_file ?? model.best_slicer_file) ? <SendToPrinterButton file={(model.printable_file ?? model.best_slicer_file)!} /> : null}
        </>
      }
      kebab={
        <OverflowMenu
          ariaLabel={t("common.moreActionsFor", { name: model.name })}
          groups={[
            {
              items: [
                { id: "page", label: t("library.preview.openPage"), icon: ExternalLinkIcon, onSelect: openPage },
                {
                  id: "fav",
                  label: model.favorite ? t("modelCard.unfavorite") : t("modelCard.favorite"),
                  icon: StarIcon,
                  onSelect: () => patchModel.mutate({ favorite: !model.favorite }),
                },
              ],
            },
            {
              label: t("common.groupDanger"),
              items: [{ id: "delete", label: t("common.delete"), icon: Trash2Icon, destructive: true, hidden: !onDelete, onSelect: () => onDelete?.(model) }],
            },
          ]}
        />
      }
    />
  );
}
