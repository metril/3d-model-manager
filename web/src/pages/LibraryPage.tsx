import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import {
  elementScroll,
  observeElementOffset,
  observeElementRect,
  observeWindowOffset,
  observeWindowRect,
  useVirtualizer,
  windowScroll,
} from "@tanstack/react-virtual";
import {
  ArchiveIcon,
  BookmarkIcon,
  ChevronDownIcon,
  FolderKanbanIcon,
  FolderTreeIcon,
  LayoutGridIcon,
  ListIcon,
  ListPlusIcon,
  PlusIcon,
  RefreshCwIcon,
  SearchIcon,
  SlidersHorizontalIcon,
  SquareLibraryIcon,
  StarIcon,
  StarOffIcon,
  TagIcon,
  Trash2Icon,
  XIcon,
} from "lucide-react";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { AddToProjectDialog } from "@/components/projects/AddToProjectDialog";
import { useCategories } from "@/api/categories";
import { useFollowedCollections } from "@/api/collections";
import { useRestoreTrash } from "@/api/trash";
import { useBulkDeleteModels, useBulkUpdateModels, useModelsQuery } from "@/api/library";
import { TagFilter } from "@/components/tags/TagFilter";
import { EMPTY_TAG_FILTER, type TagFilterValue } from "@/components/tags/tagFilter";
import { TagPicker } from "@/components/tags/TagPicker";
import { tagRefsOf } from "@/components/tags/tagRefs";
import type { TagRef } from "@/api/types";
import { useEnqueueModel } from "@/api/queue";
import { useTriggerScan } from "@/api/scan";
import { ApiError } from "@/api/client";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { FolderBrowser } from "@/components/gallery/FolderBrowser";
import { ModelCard } from "@/components/gallery/ModelCard";
import { ModelRow } from "@/components/gallery/ModelRow";
import { NewModelDialog } from "@/components/gallery/NewModelDialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { useHotkeys } from "@/hooks/useHotkeys";
import { chunkIntoRows, columnsForWidth, estimateListRowHeight, estimateRowHeight } from "@/lib/grid";
import { useDebouncedValue } from "@/lib/format";
import { findScrollParent, offsetInScrollParent } from "@/lib/scrollParent";
import {
  BLOB_FORMATS,
  type BlobFormat,
  type CategoryOut,
  type FollowedCollection,
  type ModelSummary,
} from "@/api/types";
import { FORMAT_LABELS } from "@/lib/formatMeta";
import { tagColorClass } from "@/lib/tagColors";
import { cn } from "@/lib/utils";
import type { LibrarySearch } from "@/pages/librarySearch";

const SORT_OPTIONS = [
  { value: "-updated_at", label: "library.sort.updated" },
  { value: "-created_at", label: "library.sort.added" },
  { value: "-print_count", label: "library.sort.printed" },
  { value: "name", label: "library.sort.name" },
] as const;

// Stable fallbacks so `data ?? []` does not hand `useMemo` deps a fresh array every render.
const EMPTY_COLLECTIONS: FollowedCollection[] = [];
const EMPTY_CATEGORIES: CategoryOut[] = [];

type ViewMode = "grid" | "list" | "folders";
const VIEW_MODE_KEY = "library-view";

function loadViewMode(): ViewMode {
  try {
    const stored = window.localStorage.getItem(VIEW_MODE_KEY);
    if (stored === "grid" || stored === "list" || stored === "folders") return stored;
  } catch {
    // Private browsing / disabled storage -- fall back to the default below.
  }
  return "grid";
}

function saveViewMode(mode: ViewMode): void {
  try {
    window.localStorage.setItem(VIEW_MODE_KEY, mode);
  } catch {
    // Nothing to persist to -- the toggle still works for this session.
  }
}

/** Grid / list / folders segmented control (R13b), persisted to
 * localStorage so the choice survives a reload. */
function ViewModeToggle({ value, onChange }: { value: ViewMode; onChange: (mode: ViewMode) => void }) {
  const { t } = useTranslation();
  const options: Array<{ mode: ViewMode; label: string; icon: typeof LayoutGridIcon }> = [
    { mode: "grid", label: t("library.gridView"), icon: LayoutGridIcon },
    { mode: "list", label: t("folderBrowser.listView"), icon: ListIcon },
    { mode: "folders", label: t("folderBrowser.folderView"), icon: FolderTreeIcon },
  ];
  return (
    <div role="group" aria-label={t("library.viewMode")} className="flex items-center gap-0.5 rounded-lg border border-border p-0.5">
      {options.map((option) => (
        <Button
          key={option.mode}
          type="button"
          variant={value === option.mode ? "secondary" : "ghost"}
          size="icon-sm"
          aria-label={option.label}
          aria-pressed={value === option.mode}
          onClick={() => onChange(option.mode)}
        >
          <option.icon />
        </Button>
      ))}
    </div>
  );
}

/** A single-select filter chip (used for the format facet). Rendered as a
 * button wrapping a Badge so it keeps an accessible name + `aria-pressed`. */
function FilterChip({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button type="button" aria-pressed={active} onClick={onClick} className="rounded-4xl">
      <Badge variant={active ? "default" : "outline"} className="cursor-pointer">
        {children}
      </Badge>
    </button>
  );
}

const QUICK_FORMATS: BlobFormat[] = ["stl", "3mf", "gcode"];

/** Multi-select over every file type (the chips beside it cover the common ones). */
function TypeFilter({ value, onChange }: { value: BlobFormat[]; onChange: (next: BlobFormat[]) => void }) {
  const { t } = useTranslation();
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button type="button" variant="outline" size="sm">
          {t("library.type")}{value.length > 0 ? <Badge variant="secondary">{value.length}</Badge> : null}
          <ChevronDownIcon />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-48">
        <div className="flex flex-col gap-2">
          {BLOB_FORMATS.map((format) => (
            <Label key={format} className="flex items-center gap-2 text-sm font-normal">
              <Checkbox
                checked={value.includes(format)}
                onCheckedChange={(checked) =>
                  onChange(checked === true ? [...value, format] : value.filter((f) => f !== format))
                }
              />
              {FORMAT_LABELS[format]}
            </Label>
          ))}
        </div>
      </PopoverContent>
    </Popover>
  );
}

export function LibraryPage() {
  const { t } = useTranslation();
  const search = useSearch({ strict: false }) as LibrarySearch;
  const navigate = useNavigate();

  const searchInputRef = useRef<HTMLInputElement | null>(null);
  // Filters/sort live in the URL (like collection/category/path) so Back from
  // a model detail restores them. Only the search box keeps a local draft,
  // debounced into `q`.
  const urlQ = search.q ?? "";
  const [searchInput, setSearchInput] = useState(urlQ);
  const debouncedSearch = useDebouncedValue(searchInput, 300);
  const lastSentQ = useRef(urlQ);
  function patchSearch(patch: Partial<LibrarySearch>) {
    void navigate({ to: "/library", replace: true, search: (prev: LibrarySearch) => ({ ...prev, ...patch }) });
  }
  const tagFilter = useMemo<TagFilterValue>(
    () => (search.tags ? { tags: search.tags, mode: search.tagMode ?? "any" } : EMPTY_TAG_FILTER),
    [search.tags, search.tagMode],
  );
  const fileTagFilter = useMemo<TagFilterValue>(
    () => (search.fileTags ? { tags: search.fileTags, mode: search.fileTagMode ?? "any" } : EMPTY_TAG_FILTER),
    [search.fileTags, search.fileTagMode],
  );
  function setTagFilter(next: TagFilterValue) {
    patchSearch({ tags: next.tags.length ? next.tags : undefined, tagMode: next.tags.length ? next.mode : undefined });
  }
  function setFileTagFilter(next: TagFilterValue) {
    patchSearch({
      fileTags: next.tags.length ? next.tags : undefined,
      fileTagMode: next.tags.length ? next.mode : undefined,
    });
  }
  // The backend's `format` filter takes a comma-separated list. The quick
  // chips set exactly one ("All" clears it); the Type multi-select holds several.
  const activeFormats = useMemo(
    () => (search.format ?? []).filter((f): f is BlobFormat => (BLOB_FORMATS as readonly string[]).includes(f)),
    [search.format],
  );
  function setActiveFormats(next: BlobFormat[]) {
    patchSearch({ format: next.length ? next : undefined });
  }
  const slicedOnly = search.sliced === true;
  const favoritesOnly = search.fav === true;
  const archivedOnly = search.archived === true;
  function setSlicedOnly(next: boolean) {
    patchSearch({ sliced: next || undefined });
  }
  function setFavoritesOnly(next: boolean) {
    patchSearch({ fav: next || undefined });
  }
  function setArchivedOnly(next: boolean) {
    patchSearch({ archived: next || undefined });
  }
  // The collection and category facets are derived LIVE from the search
  // params every render -- a sidebar collection/category link clicked while
  // already on `/library` only changes the search params (same route), so a
  // one-shot `useState` seed would never see the update. Setting either
  // writes back to the URL (`goToCollection` / `goToCategory` below) rather
  // than local state, which is what makes the sidebar's own links (and the
  // browser back button) agree with these chips.
  const activeCollection = search.collection;
  const activeCategory = search.category;

  function goToCollection(next: number | undefined) {
    void navigate({ to: "/library", search: (prev: LibrarySearch) => ({ ...prev, collection: next }) });
  }

  function goToCategory(next: number | undefined) {
    void navigate({ to: "/library", search: (prev: LibrarySearch) => ({ ...prev, category: next }) });
  }
  const sort = SORT_OPTIONS.some((o) => o.value === search.sort) ? (search.sort as string) : "-updated_at";
  function setSort(next: string) {
    patchSearch({ sort: next === "-updated_at" ? undefined : next });
  }

  // Draft -> URL (debounced), and URL -> draft only for external changes
  // (Back, sidebar link, clear): skip when the URL value is what we just sent
  // or already equals the draft, so a slow debounce can't be clobbered.
  useEffect(() => {
    if (debouncedSearch === urlQ || debouncedSearch === lastSentQ.current) return;
    lastSentQ.current = debouncedSearch;
    patchSearch({ q: debouncedSearch || undefined });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debouncedSearch]);
  useEffect(() => {
    if (urlQ === searchInput || urlQ === lastSentQ.current) return;
    lastSentQ.current = urlQ;
    setSearchInput(urlQ);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlQ]);
  const [viewMode, setViewMode] = useState<ViewMode>(loadViewMode);
  // Folder view's current directory DOES live in the URL bidirectionally
  // (unlike the one-way-seed facets above) -- breadcrumbs and deep links
  // need it round-tripped, so it's read straight from `search` rather than
  // mirrored into local state.
  const path = search.path ?? "";

  function handleViewModeChange(mode: ViewMode) {
    setViewMode(mode);
    saveViewMode(mode);
  }

  function goToPath(nextPath: string) {
    void navigate({ to: "/library", search: (prev: LibrarySearch) => ({ ...prev, path: nextPath || undefined }) });
  }

  const triggerScan = useTriggerScan();
  const { can } = useAuth();
  function startScan() {
    triggerScan.mutate(undefined, {
      onSuccess: () =>
        toast.success(t("library.scanStarted"), {
          action: { label: t("shell.viewJobs"), onClick: () => void navigate({ to: "/system/jobs" }) },
        }),
    });
  }

  // Selection is implicit (no select-mode toggle button): per-visit UI
  // state only, same as the facets above -- never persisted, never written
  // to the URL.
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  // R9-A item 6: the anchor for shift+click range selection -- the index of
  // the most recently (modified-)clicked card, cleared whenever selection is
  // exited so a later range doesn't reach back into a previous selection.
  const [lastSelectedIndex, setLastSelectedIndex] = useState<number | null>(null);
  // R9-C item 5: lifted here (rather than local to `SelectionActionBar`) so
  // the `Delete` hotkey -- fired from anywhere on the page, not just while
  // focus is inside the selection bar -- can open it.
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);

  function clearSelection() {
    setSelectedIds(new Set());
    setLastSelectedIndex(null);
  }

  function toggleSelected(id: number, next: boolean) {
    setSelectedIds((prev) => {
      const updated = new Set(prev);
      if (next) updated.add(id);
      else updated.delete(id);
      return updated;
    });
  }

  /** Ctrl/Cmd toggles just this card; Shift selects the inclusive range from
   * `lastSelectedIndex` (or this index, if there isn't one yet) through this
   * index, adding to the existing selection rather than replacing it. */
  function handleModifiedClick(event: React.MouseEvent, index: number) {
    if (event.shiftKey) {
      const anchor = lastSelectedIndex ?? index;
      const [lo, hi] = anchor <= index ? [anchor, index] : [index, anchor];
      const rangeIds = items.slice(lo, hi + 1).map((model) => model.id);
      setSelectedIds((prev) => new Set([...prev, ...rangeIds]));
    } else {
      const model = items[index];
      if (model) toggleSelected(model.id, !selectedIds.has(model.id));
    }
    setLastSelectedIndex(index);
  }

  const collectionsQuery = useFollowedCollections();
  const collections = collectionsQuery.data ?? EMPTY_COLLECTIONS;
  const activeCollectionTitle = collections.find((collection) => collection.id === activeCollection)?.title;
  const categoriesQuery = useCategories();
  const categories = categoriesQuery.data ?? EMPTY_CATEGORIES;

  const filters = useMemo(
    () => ({
      q: debouncedSearch || undefined,
      tags: tagFilter.tags.length ? tagFilter.tags : undefined,
      tagMode: tagFilter.tags.length > 1 ? tagFilter.mode : undefined,
      fileTags: fileTagFilter.tags.length ? fileTagFilter.tags : undefined,
      fileTagMode: fileTagFilter.tags.length > 1 ? fileTagFilter.mode : undefined,
      format: activeFormats.length ? activeFormats.join(",") : undefined,
      has_sliced: slicedOnly || undefined,
      collection: activeCollection,
      category: activeCategory,
      favorite: favoritesOnly || undefined,
      archived: archivedOnly || undefined,
      sort,
    }),
    [
      debouncedSearch,
      tagFilter,
      fileTagFilter,
      activeFormats,
      slicedOnly,
      favoritesOnly,
      archivedOnly,
      activeCollection,
      activeCategory,
      sort,
    ],
  );

  const modelsQuery = useModelsQuery(filters);
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = modelsQuery;
  const items = useMemo(
    () => modelsQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [modelsQuery.data],
  );
  // Selection is per filter set: ids/anchor index from a previous result set
  // must not survive a filter or sort change.
  const filtersKey = JSON.stringify(filters);
  const prevFiltersKey = useRef(filtersKey);
  useEffect(() => {
    if (prevFiltersKey.current === filtersKey) return;
    prevFiltersKey.current = filtersKey;
    clearSelection();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filtersKey]);
  const selectedItems = useMemo(() => items.filter((model) => selectedIds.has(model.id)), [items, selectedIds]);

  function selectAll() {
    setSelectedIds(new Set(items.map((model) => model.id)));
  }

  // R9-C item 5: `/` and `Escape` always make sense; `a` only selects
  // everything while a selection is already active (otherwise a bare "a"
  // while typing in the search box would be indistinguishable from typing
  // an "a" -- the hook already guards inputs, but scoping this one to an
  // active selection too keeps it from firing over any other future
  // non-input surface). `mod+a` always selects all, `Escape` clears the
  // selection, and `Delete` opens the existing bulk-delete confirm.
  useHotkeys({
    "/": () => searchInputRef.current?.focus(),
    // Fix wave finding 5: Radix dialogs/popovers (ConfirmDialog,
    // NewModelDialog, the Tags/Collection popovers) already handle their own
    // Escape via `DismissableLayer` -- if one of those is open, this
    // document-level handler must NOT also fire, or dismissing e.g. the
    // bulk-delete confirm silently discards the whole selection underneath
    // it. Radix content renders `role="dialog"` for both `Dialog` and
    // `Popover` in this codebase (see `node_modules/@radix-ui/react-popover`)
    // with `data-state="open"` while mounted/open.
    Escape: (event) => {
      if (document.querySelector('[role="dialog"][data-state="open"]')) return;
      if (event.target instanceof Element && event.target.closest('[role="dialog"]')) return;
      clearSelection();
    },
    ...(selectedIds.size > 0 ? { a: () => selectAll() } : {}),
    "mod+a": () => selectAll(),
    Delete: () => {
      if (selectedItems.length > 0) setDeleteConfirmOpen(true);
    },
  });

  // R9-A item 2: virtualize the grid by row rather than by card, since
  // `useWindowVirtualizer` measures along a single axis and the grid wraps.
  // Column count and container width both track the grid container's own
  // ResizeObserver (mirroring the `grid-cols-*` breakpoints below) rather
  // than the viewport, so both stay correct regardless of any surrounding
  // chrome.
  //
  // Fix wave finding 1: this used to be a plain `useRef` + a `[]`-deps
  // `useEffect` that read `gridRef.current` -- on a normal page load the
  // FIRST render is always the `modelsQuery.isLoading` skeleton branch (see
  // below), which never mounts this grid `<div>` at all, so the effect ran
  // once against `null`, bailed, and never got another chance to attach once
  // the real grid mounted. A callback ref fixes it structurally: it fires
  // exactly when React actually mounts/unmounts the node, in whichever
  // branch that happens, and measures synchronously via
  // `getBoundingClientRect()` the moment it attaches instead of waiting for
  // the observer's first async callback.
  const gridNodeRef = useRef<HTMLDivElement | null>(null);
  const gridObserverRef = useRef<ResizeObserver | null>(null);
  const [columns, setColumns] = useState(() => columnsForWidth(0));
  const [containerWidth, setContainerWidth] = useState(0);
  // The app shell scrolls inside <main>, not the window, so virtualize against
  // the grid's nearest scrollable ancestor (window only if none exists).
  const [scrollEl, setScrollEl] = useState<HTMLElement | null>(null);
  const [scrollMargin, setScrollMargin] = useState(0);

  const gridRef = useCallback((node: HTMLDivElement | null) => {
    gridObserverRef.current?.disconnect();
    gridObserverRef.current = null;
    gridNodeRef.current = node;
    if (!node) return;

    const parent = findScrollParent(node);
    setScrollEl(parent);
    setScrollMargin(offsetInScrollParent(node, parent));

    const rect = node.getBoundingClientRect();
    setColumns(columnsForWidth(rect.width));
    setContainerWidth(rect.width);

    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? 0;
      setColumns(columnsForWidth(width));
      setContainerWidth(width);
    });
    observer.observe(node);
    gridObserverRef.current = observer;
  }, []);

  // List view is always one item per row -- `chunkIntoRows(items, 1)`
  // already degenerates to that, so the grid's own column count just isn't
  // consulted for row-chunking or the painted `gridTemplateColumns` in that
  // mode (see the render branch below).
  const effectiveColumns = viewMode === "list" ? 1 : columns;
  const rows = useMemo(() => chunkIntoRows(items, effectiveColumns), [items, effectiveColumns]);

  // Fix round 1: cards are aspect-square, so a row's height scales directly
  // with column width -- a single fixed guess (e.g. one number for both a
  // 2-column phone layout and a 5-column desktop one) overlaps or gaps rows
  // in production. `estimateRowHeight` derives it from the container's own
  // measured width instead; `measure()` below re-runs the virtualizer's
  // layout whenever that estimate changes (width/column changes). List rows
  // are a fixed height regardless of width (`estimateListRowHeight`).
  const rowHeightEstimate = useMemo(
    () => (viewMode === "list" ? estimateListRowHeight() : estimateRowHeight(containerWidth, columns)),
    [viewMode, containerWidth, columns],
  );
  // oxlint-disable-next-line react/incompatible-library -- TanStack Virtual returns unmemoizable functions; compiler skips this component, which is intended
  const rowVirtualizer = useVirtualizer<Element, Element>({
    count: rows.length,
    estimateSize: () => rowHeightEstimate,
    overscan: 3,
    scrollMargin,
    getScrollElement: () => scrollEl ?? (window as unknown as Element),
    observeElementRect: (instance, cb) =>
      scrollEl ? observeElementRect(instance as never, cb) : observeWindowRect(instance as never, cb),
    observeElementOffset: (instance, cb) =>
      scrollEl ? observeElementOffset(instance as never, cb) : observeWindowOffset(instance as never, cb),
    scrollToFn: scrollEl ? elementScroll : (windowScroll as never),
    // The default measures via ResizeObserver entries / getBoundingClientRect,
    // which is exactly right in a real browser -- but jsdom (tests) reports
    // 0 for every element's layout box, which would otherwise collapse every
    // row to zero height and defeat virtualization. Falling back to the
    // (now width-aware) estimate keeps behavior correct in both.
    measureElement: (element) => {
      const height = element.getBoundingClientRect().height;
      return height > 0 ? height : rowHeightEstimate;
    },
  });

  // Filter bars etc. can shift the grid without resizing it; resync the margin.
  useLayoutEffect(() => {
    const node = gridNodeRef.current;
    if (!node) return;
    const next = offsetInScrollParent(node, scrollEl);
    if (Math.abs(next - scrollMargin) >= 1) setScrollMargin(next);
  }, [scrollEl, scrollMargin, rows.length, containerWidth, columns, viewMode]);

  useEffect(() => {
    rowVirtualizer.measure();
    // Only re-measure when the estimate itself changes -- `rowVirtualizer`
    // is a new object identity every render and would otherwise re-run this
    // on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rowHeightEstimate]);

  const virtualRows = rowVirtualizer.getVirtualItems();

  useEffect(() => {
    const lastVisible = virtualRows.at(-1);
    if (!lastVisible) return;
    if (lastVisible.index >= rows.length - 1 && hasNextPage && !isFetchingNextPage) {
      void fetchNextPage();
    }
  }, [virtualRows, rows.length, hasNextPage, isFetchingNextPage, fetchNextPage]);

  const isEmpty = !modelsQuery.isLoading && items.length === 0;

  const extraFilterCount =
    (slicedOnly ? 1 : 0) +
    (favoritesOnly ? 1 : 0) +
    (archivedOnly ? 1 : 0) +
    (activeCollection !== undefined ? 1 : 0) +
    (activeCategory !== undefined ? 1 : 0) +
    (tagFilter.tags.length > 0 ? 1 : 0) +
    (fileTagFilter.tags.length > 0 ? 1 : 0);

  const hasActiveFilters = extraFilterCount > 0 || activeFormats.length > 0 || debouncedSearch.length > 0;
  function clearFilters() {
    setSearchInput("");
    lastSentQ.current = "";
    patchSearch({
      q: undefined,
      tags: undefined,
      tagMode: undefined,
      fileTags: undefined,
      fileTagMode: undefined,
      format: undefined,
      sliced: undefined,
      fav: undefined,
      archived: undefined,
      collection: undefined,
      category: undefined,
    });
  }

  const secondaryFilters = (
    <>
      {categories.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={t("library.filterCategory")}>
          <FilterChip active={!activeCategory} onClick={() => goToCategory(undefined)}>
            {t("library.allCategories")}
          </FilterChip>
          {categories.map((category) => (
            <FilterChip
              key={category.id}
              active={activeCategory === category.id}
              onClick={() => goToCategory(activeCategory === category.id ? undefined : category.id)}
            >
              <span
                aria-hidden="true"
                className={cn("size-1.5 rounded-full", tagColorClass(category.color) ?? "bg-muted-foreground")}
              />
              {category.name}
            </FilterChip>
          ))}
        </div>
      )}
      <Label className="flex items-center gap-2 text-sm font-normal">
        <Checkbox checked={slicedOnly} onCheckedChange={(checked) => setSlicedOnly(checked === true)} />
        {t("library.slicedOnly")}
      </Label>
      <FilterChip active={favoritesOnly} onClick={() => setFavoritesOnly(!favoritesOnly)}>
        <StarIcon className={favoritesOnly ? "fill-current" : undefined} />
        {t("library.favorites")}
      </FilterChip>
      <FilterChip active={archivedOnly} onClick={() => setArchivedOnly(!archivedOnly)}>
        <ArchiveIcon />
        {t("library.includeArchived")}
      </FilterChip>
      <TagFilter value={tagFilter} onChange={setTagFilter} label={t("library.tags")} countKey="models" />
      <TagFilter value={fileTagFilter} onChange={setFileTagFilter} label={t("library.hasFileTagged")} countKey="model_files" />
      <Popover>
        <PopoverTrigger asChild>
          <Button type="button" variant="outline" size="sm">
            <BookmarkIcon /> {activeCollectionTitle ? t("library.collectionNamed", { title: activeCollectionTitle }) : t("library.collection")}
          </Button>
        </PopoverTrigger>
        <PopoverContent align="start" className="w-64">
          <div className="flex flex-wrap gap-1.5">
            {collections.map((collection) => (
              <button
                key={collection.id}
                type="button"
                onClick={() => goToCollection(activeCollection === collection.id ? undefined : collection.id)}
              >
                <Badge variant={activeCollection === collection.id ? "default" : "outline"} className="cursor-pointer">
                  {`${collection.title} (${collection.site})`}
                </Badge>
              </button>
            ))}
            {collections.length === 0 && <p className="text-xs text-muted-foreground">{t("library.noCollections")}</p>}
          </div>
        </PopoverContent>
      </Popover>
    </>
  );


  return (
    <div className="space-y-5">
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-56 max-w-sm flex-1 basis-full sm:basis-0">
            <SearchIcon className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              ref={searchInputRef}
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
              placeholder={t("library.searchPlaceholder")}
              className="pl-8"
              aria-label={t("library.searchLabel")}
            />
          </div>
          <Select value={sort} onValueChange={setSort}>
            <SelectTrigger aria-label={t("library.sortBy")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {SORT_OPTIONS.map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {t(option.label)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <div className="flex-1" />
          <ViewModeToggle value={viewMode} onChange={handleViewModeChange} />
          {can("settings:write") ? (
            <Button type="button" variant="outline" disabled={triggerScan.isPending} onClick={startScan}>
              <RefreshCwIcon className={triggerScan.isPending ? "animate-spin" : undefined} />
              {t("library.scanLibrary")}
            </Button>
          ) : null}
          {can("library:write") ? (
            <NewModelDialog
              trigger={
                <Button type="button">
                  <PlusIcon /> {t("newModel.title")}
                </Button>
              }
            />
          ) : null}
        </div>

        {viewMode !== "folders" && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={t("library.filterFormat")}>
              <FilterChip active={activeFormats.length === 0} onClick={() => setActiveFormats([])}>
                {t("library.all")}
              </FilterChip>
              {QUICK_FORMATS.map((format) => (
                <FilterChip
                  key={format}
                  active={activeFormats.length === 1 && activeFormats[0] === format}
                  onClick={() =>
                    setActiveFormats(activeFormats.length === 1 && activeFormats[0] === format ? [] : [format])
                  }
                >
                  {FORMAT_LABELS[format]}
                </FilterChip>
              ))}
              <TypeFilter value={activeFormats} onChange={setActiveFormats} />
            </div>

            {/* Below sm everything else lives in a Filters sheet so the grid
                stays above the fold. */}
            <div className="sm:hidden">
              <Sheet>
                <SheetTrigger asChild>
                  <Button type="button" variant="outline" size="sm">
                    <SlidersHorizontalIcon /> {t("library.filters")}
                    {extraFilterCount > 0 ? <Badge variant="secondary">{extraFilterCount}</Badge> : null}
                  </Button>
                </SheetTrigger>
                <SheetContent side="bottom" className="max-h-[85svh] overflow-y-auto">
                  <SheetHeader>
                    <SheetTitle>{t("library.filters")}</SheetTitle>
                    <SheetDescription className="sr-only">{t("library.narrow")}</SheetDescription>
                  </SheetHeader>
                  <div className="flex flex-col items-start gap-4 px-4 pb-6">{secondaryFilters}</div>
                </SheetContent>
              </Sheet>
            </div>
            <div className="hidden flex-wrap items-center gap-x-3 gap-y-2 sm:flex">{secondaryFilters}</div>
          </div>
        )}
      </div>

      {viewMode === "folders" ? (
        <FolderBrowser path={path} onNavigate={goToPath} />
      ) : modelsQuery.isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6">
          {Array.from({ length: 12 }).map((_, index) => (
            <Skeleton key={index} className="aspect-[3/4] w-full rounded-xl" />
          ))}
        </div>
      ) : modelsQuery.isError ? (
        <Card className="mx-auto mt-12 max-w-md">
          <CardHeader className="items-center text-center">
            <CardTitle>{t("library.loadError")}</CardTitle>
            <CardDescription>
              {modelsQuery.error instanceof ApiError
                ? modelsQuery.error.detail
                : t("library.loadErrorBody")}
            </CardDescription>
          </CardHeader>
          <div className="flex justify-center pb-4">
            <Button type="button" onClick={() => void modelsQuery.refetch()}>
              {t("common.retry")}
            </Button>
          </div>
        </Card>
      ) : isEmpty ? (
        <EmptyState
          className="mt-12"
          icon={SquareLibraryIcon}
          title={hasActiveFilters ? t("library.empty.filtered") : t("library.empty.none")}
          action={
            hasActiveFilters ? (
              <Button type="button" variant="outline" onClick={clearFilters}>
                {t("library.empty.clear")}
              </Button>
            ) : can("library:write") ? (
              <Button asChild>
                <Link to="/add">{t("library.empty.add")}</Link>
              </Button>
            ) : undefined
          }
        />
      ) : (
        <>
          <div ref={gridRef} className="relative w-full" style={{ height: rowVirtualizer.getTotalSize() }}>
            {virtualRows.map((virtualRow) => {
              const row = rows[virtualRow.index] ?? [];
              if (viewMode === "list") {
                const model = row[0];
                if (!model) return null;
                return (
                  <div
                    key={virtualRow.key}
                    data-index={virtualRow.index}
                    ref={rowVirtualizer.measureElement}
                    className="absolute top-0 left-0 w-full"
                    style={{ transform: `translateY(${virtualRow.start - rowVirtualizer.options.scrollMargin}px)` }}
                  >
                    <ModelRow
                      model={model}
                      index={virtualRow.index}
                      selected={selectedIds.has(model.id)}
                      onSelectChange={toggleSelected}
                      onModifiedClick={handleModifiedClick}
                    />
                  </div>
                );
              }
              return (
                <div
                  key={virtualRow.key}
                  data-index={virtualRow.index}
                  ref={rowVirtualizer.measureElement}
                  className="absolute top-0 left-0 grid w-full gap-4 pb-4"
                  style={{
                    transform: `translateY(${virtualRow.start - rowVirtualizer.options.scrollMargin}px)`,
                    // Fix wave finding 2: this MUST be driven by the same
                    // `columns` state that `chunkIntoRows` used to build
                    // `row` below -- viewport-based Tailwind `grid-cols-*`
                    // classes measure the *viewport*, while `columns` (and
                    // `chunkIntoRows`) measure the grid *container*
                    // (viewport minus the sidebar/padding chrome), so the two
                    // disagreed at every width where that chrome mattered.
                    gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
                  }}
                >
                  {row.map((model, columnIndex) => (
                    <ModelCard
                      key={model.id}
                      model={model}
                      index={virtualRow.index * columns + columnIndex}
                      selected={selectedIds.has(model.id)}
                      onSelectChange={toggleSelected}
                      onModifiedClick={handleModifiedClick}
                    />
                  ))}
                </div>
              );
            })}
          </div>
          {modelsQuery.isFetchingNextPage && (
            <p className="py-4 text-center text-sm text-muted-foreground">{t("library.loadingMore")}</p>
          )}
        </>
      )}

      {selectedItems.length > 0 && (
        <SelectionActionBar
          selectedItems={selectedItems}
          onDone={clearSelection}
          deleteConfirmOpen={deleteConfirmOpen}
          onDeleteConfirmOpenChange={setDeleteConfirmOpen}
        />
      )}
    </div>
  );
}

/** Floating bulk-action bar (fixed bottom-center) shown once at least one
 * model is checked in select mode. Tag add/remove and favorite go through
 * `useBulkUpdateModels` (`POST /models/bulk`); queueing has no bulk endpoint,
 * so it loops `useEnqueueModel` over the selection instead. Delete goes
 * through `useBulkDeleteModels` (`POST /models/bulk-delete`, Round 11 T1). */
function SelectionActionBar({
  selectedItems,
  onDone,
  deleteConfirmOpen,
  onDeleteConfirmOpenChange,
}: {
  selectedItems: ModelSummary[];
  onDone: () => void;
  deleteConfirmOpen: boolean;
  onDeleteConfirmOpenChange: (open: boolean) => void;
}) {
  const { t } = useTranslation();
  const [queueing, setQueueing] = useState(false);
  const [projectOpen, setProjectOpen] = useState(false);

  const bulkUpdate = useBulkUpdateModels();
  const bulkDelete = useBulkDeleteModels();
  const restoreTrash = useRestoreTrash();
  // `silentError`: this loops one enqueue mutation per selected model and
  // toasts a single summary below -- the global per-mutation error toast
  // would otherwise fire once per failed model on top of it.
  const enqueueModel = useEnqueueModel({ silentError: true });

  const ids = selectedItems.map((model) => model.id);
  const slugs = selectedItems.map((model) => model.slug);
  const tagsOnSelection: TagRef[] = [
    ...new Map(selectedItems.flatMap((model) => tagRefsOf(model)).map((tag) => [tag.name, tag])).values(),
  ].sort((a, b) => a.name.localeCompare(b.name));

  // The actions are mutually exclusive while any of them is in flight --
  // most importantly Delete vs the enqueue loop: models can otherwise be
  // hard-deleted out from under their own still-landing queue POSTs. The
  // `isPending` flags drive the `disabled` props (they re-render); `claim()`
  // is what actually holds the line, since two Enter presses in the SAME
  // tick both read the pre-render `isPending: false` and would otherwise
  // both fire.
  const busy = bulkUpdate.isPending || bulkDelete.isPending || queueing;
  const inFlight = useRef(false);

  /** Takes the single action slot, or returns false if something holds it. */
  function claim(): boolean {
    if (busy || inFlight.current) return false;
    inFlight.current = true;
    return true;
  }

  function release() {
    inFlight.current = false;
  }

  function addTag(tag: TagRef) {
    if (!claim()) return;
    bulkUpdate.mutate(
      { ids, add_tags: [tag.name] },
      {
        onSettled: release,
        onSuccess: (result) => {
          toast.success(t("library.tagged", { count: result.updated }));
          onDone();
        },
      },
    );
  }

  function removeTag(tag: TagRef) {
    if (!claim()) return;
    bulkUpdate.mutate(
      { ids, remove_tags: [tag.name] },
      {
        onSettled: release,
        onSuccess: (result) => {
          toast.success(t("library.untagged", { count: result.updated }));
          onDone();
        },
      },
    );
  }

  function favoriteSelection(favorite: boolean) {
    if (!claim()) return;
    bulkUpdate.mutate(
      { ids, favorite },
      {
        onSettled: release,
        onSuccess: (result) => {
          toast.success(t(favorite ? "library.favorited" : "library.unfavorited", { count: result.updated }));
          // Non-destructive -- keep the selection live instead of exiting.
        },
      },
    );
  }

  async function addToQueue() {
    if (!claim()) return;
    setQueueing(true);
    try {
      const results = await Promise.allSettled(ids.map((id) => enqueueModel.mutateAsync(id)));
      const succeeded = results.filter((result) => result.status === "fulfilled").length;
      const failed = results.length - succeeded;
      if (succeeded > 0) toast.success(t("library.queued", { count: succeeded }));
      // Fix-review F3: `Promise.allSettled` swallows rejections silently --
      // without this, a total failure (e.g. every model already queued)
      // left the user with no feedback at all.
      if (failed > 0) toast.error(t("library.queueFailed", { count: failed }));
    } finally {
      setQueueing(false);
      release();
    }
  }

  function deleteSelection() {
    if (!claim()) return;
    // No local onError: queryClient.ts's global MutationCache.onError
    // already toasts the ApiError detail. The selection survives a failure
    // either way -- there's nothing to exit out of if the delete didn't
    // happen (or only partially happened; the hook's onSettled refetch
    // reconciles the gallery in that case).
    bulkDelete.mutate(
      { ids, slugs },
      {
        onSettled: release,
        onSuccess: (result) => {
          toast.success(
            t("library.trashed", { count: result.deleted }),
            {
              action: {
                label: t("library.undo"),
                onClick: () =>
                  restoreTrash.mutate(ids, {
                    onSuccess: () => toast.success(t("library.restored")),
                  }),
              },
            },
          );
          onDone();
        },
      },
    );
  }

  return (
    <Card className="fixed inset-x-0 bottom-6 z-40 mx-auto w-fit flex-row items-center gap-3 px-4 py-2.5 shadow-lg">
      <span className="text-sm font-medium">
        {t("library.selected", { n: selectedItems.length })}
      </span>

      <TagPicker
        onPick={addTag}
        align="center"
        disabled={busy}
        trigger={
          <Button type="button" variant="outline" size="sm" disabled={busy}>
            <TagIcon /> {t("library.addTag")}
          </Button>
        }
      />

      <TagPicker
        onPick={removeTag}
        options={tagsOnSelection}
        align="center"
        disabled={busy || tagsOnSelection.length === 0}
        trigger={
          <Button type="button" variant="outline" size="sm" disabled={busy || tagsOnSelection.length === 0}>
            <XIcon /> {t("library.removeTag")}
          </Button>
        }
      />

      <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => favoriteSelection(true)}>
        <StarIcon /> {t("library.favorite")}
      </Button>

      <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => favoriteSelection(false)}>
        <StarOffIcon /> {t("library.unfavorite")}
      </Button>

      <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => void addToQueue()}>
        <ListPlusIcon /> {t("library.addToQueue")}
      </Button>

      <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => setProjectOpen(true)}>
        <FolderKanbanIcon /> {t("library.addToProject")}
      </Button>
      <AddToProjectDialog
        open={projectOpen}
        onOpenChange={setProjectOpen}
        modelIds={ids}
        onDone={onDone}
      />

      <ConfirmDialog
        trigger={
          <Button type="button" variant="destructive" size="sm" disabled={busy}>
            <Trash2Icon /> {t("common.delete")}
          </Button>
        }
        open={deleteConfirmOpen}
        onOpenChange={onDeleteConfirmOpenChange}
        title={t("library.trashTitle", { count: ids.length })}
        description={t("library.trashDesc")}
        confirmLabel={t("library.moveToTrash")}
        destructive
        onConfirm={deleteSelection}
      />

      <Button type="button" variant="ghost" size="sm" onClick={onDone}>
        {t("common.cancel")}
      </Button>
    </Card>
  );
}
