import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { ArchiveIcon, BookmarkIcon, FileIcon, FilterIcon, ShapesIcon, StarIcon, TagIcon } from "lucide-react";

import { useTags } from "@/api/tags";
import { BLOB_FORMATS, type BlobFormat, type CategoryOut, type FollowedCollection } from "@/api/types";
import { TagFilter } from "@/components/tags/TagFilter";
import type { TagFilterValue } from "@/components/tags/tagFilter";
import { FilterSidebar, type SidebarSection } from "@/components/ui/filter-sidebar";
import type { SidebarPrefs } from "@/hooks/useSidebarPrefs";
import { FORMAT_LABELS } from "@/lib/formatMeta";
import { tagColorClass } from "@/lib/tagColors";
import { cn } from "@/lib/utils";

const TOP_TAGS = 12;
/** Formats listed up front; the rest (images, docs, video) sit behind "More formats". */
const PRIMARY_FORMATS: BlobFormat[] = ["stl", "3mf", "step", "obj", "gcode_3mf", "gcode"];

export interface LibraryFilters {
  categories: CategoryOut[];
  activeCategory: number | undefined;
  onCategory: (id: number | undefined) => void;
  formats: BlobFormat[];
  onFormats: (next: BlobFormat[]) => void;
  tagFilter: TagFilterValue;
  onTagFilter: (next: TagFilterValue) => void;
  fileTagFilter: TagFilterValue;
  onFileTagFilter: (next: TagFilterValue) => void;
  slicedOnly: boolean;
  onSliced: (next: boolean) => void;
  favoritesOnly: boolean;
  onFavorites: (next: boolean) => void;
  archivedOnly: boolean;
  onArchived: (next: boolean) => void;
  collections: FollowedCollection[];
  activeCollection: number | undefined;
  onCollection: (id: number | undefined) => void;
}

/** Library facets as a pinned, collapsible sidebar: Show (sliced / favourites / archived),
 * Categories, Formats, Tags (top tags plus the any/all and file-tag pickers) and Collections.
 * Every item is a toggle bound to the URL-backed filters owned by `LibraryPage`. */
export function LibraryFilterSidebar({
  filters,
  prefs,
  className,
  filtersOn,
}: {
  filters: LibraryFilters;
  prefs: SidebarPrefs;
  className?: string;
  filtersOn?: number;
}) {
  const { t } = useTranslation();
  const tagsQuery = useTags();
  const topTags = useMemo(
    () => [...(tagsQuery.data ?? [])].sort((a, b) => (b.counts?.models ?? 0) - (a.counts?.models ?? 0)).slice(0, TOP_TAGS),
    [tagsQuery.data],
  );
  const f = filters;
  const [moreFormats, setMoreFormats] = useState(false);
  const shownFormats = BLOB_FORMATS.filter((format) => moreFormats || PRIMARY_FORMATS.includes(format) || f.formats.includes(format));
  const hasMoreFormats = shownFormats.length < BLOB_FORMATS.length;

  const sections: SidebarSection[] = [
    {
      id: "show",
      label: t("library.show"),
      icon: FilterIcon,
      items: [
        { id: "sliced", label: t("library.slicedOnly"), active: f.slicedOnly, onSelect: () => f.onSliced(!f.slicedOnly) },
        {
          id: "fav",
          label: t("library.favorites"),
          marker: <StarIcon className={cn("size-3.5", f.favoritesOnly && "fill-current")} />,
          active: f.favoritesOnly,
          onSelect: () => f.onFavorites(!f.favoritesOnly),
        },
        {
          id: "archived",
          label: t("library.includeArchived"),
          marker: <ArchiveIcon className="size-3.5" />,
          active: f.archivedOnly,
          onSelect: () => f.onArchived(!f.archivedOnly),
        },
      ],
    },
    {
      id: "categories",
      label: t("library.categories"),
      icon: ShapesIcon,
      hidden: f.categories.length === 0,
      items: [
        { id: "all", label: t("library.allCategories"), active: f.activeCategory === undefined, onSelect: () => f.onCategory(undefined) },
        ...f.categories.map((category) => ({
          id: String(category.id),
          label: category.name,
          count: category.model_count,
          marker: <span aria-hidden="true" className={cn("size-2 rounded-full", tagColorClass(category.color) ?? "bg-muted-foreground")} />,
          active: f.activeCategory === category.id,
          onSelect: () => f.onCategory(f.activeCategory === category.id ? undefined : category.id),
        })),
      ],
    },
    {
      id: "formats",
      label: t("library.formats"),
      icon: FileIcon,
      items: [
        { id: "all", label: t("library.all"), active: f.formats.length === 0, onSelect: () => f.onFormats([]) },
        ...shownFormats.map((format) => ({
          id: format,
          label: FORMAT_LABELS[format],
          active: f.formats.includes(format),
          onSelect: () => f.onFormats(f.formats.includes(format) ? f.formats.filter((x) => x !== format) : [...f.formats, format]),
        })),
        ...(hasMoreFormats || moreFormats
          ? [{ id: "more", label: moreFormats ? t("library.fewerFormats") : t("library.moreFormats"), onSelect: () => setMoreFormats(!moreFormats) }]
          : []),
      ],
    },
    {
      id: "tags",
      label: t("library.tags"),
      icon: TagIcon,
      items: topTags.map((tag) => ({
        id: String(tag.id),
        label: tag.name,
        count: tag.counts?.models,
        marker: <span aria-hidden="true" className="text-muted-foreground">#</span>,
        active: f.tagFilter.tags.includes(tag.id),
        onSelect: () =>
          f.onTagFilter({
            ...f.tagFilter,
            tags: f.tagFilter.tags.includes(tag.id) ? f.tagFilter.tags.filter((id) => id !== tag.id) : [...f.tagFilter.tags, tag.id],
          }),
      })),
      children: (
        <div className="mt-1 flex flex-wrap gap-1.5 px-2">
          <TagFilter value={f.tagFilter} onChange={f.onTagFilter} label={t("library.tags")} countKey="models" />
          <TagFilter value={f.fileTagFilter} onChange={f.onFileTagFilter} label={t("library.hasFileTagged")} countKey="model_files" />
        </div>
      ),
    },
    {
      id: "collections",
      label: t("library.collection"),
      icon: BookmarkIcon,
      hidden: f.collections.length === 0,
      items: f.collections.map((collection) => ({
        id: String(collection.id),
        label: collection.title,
        active: f.activeCollection === collection.id,
        onSelect: () => f.onCollection(f.activeCollection === collection.id ? undefined : collection.id),
      })),
    },
  ];

  return (
    <FilterSidebar
      sections={sections}
      title={t("library.filters")}
      filtersOn={filtersOn}
      prefs={prefs}
      ariaLabel={t("library.filters")}
      collapseLabel={t("library.collapseFilters")}
      expandLabel={t("library.expandFilters")}
      resizeLabel={t("library.resizeFilters")}
      className={className}
    />
  );
}
