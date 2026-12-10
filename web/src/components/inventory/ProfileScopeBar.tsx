/**
 * Scope sidebar for `/inventory/profiles`: which printer / nozzle / layer height
 * the Profiles, Recipes and Pipelines lists are scoped to, plus a debounced
 * search. State lives in the URL (`profilesSearch.ts`); the nozzle shown is
 * server-resolved (live -> last seen -> assumed) unless the user overrides it.
 */
import { CircleDotIcon, LayersIcon, PrinterIcon, SearchIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { usePrinters } from "@/api/printers";
import { useProfileList } from "@/api/slicing";
import type { NozzleSource } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { FilterSidebar, type SidebarSection } from "@/components/ui/filter-sidebar";
import type { SidebarPrefs } from "@/hooks/useSidebarPrefs";
import { SwitchRow } from "@/components/ui/switch-row";
import type { ProfilesSearch } from "@/pages/profilesSearch";

const NOZZLES = [0.2, 0.4, 0.6, 0.8];
const SOURCE_KEY: Record<NozzleSource, string> = {
  override: "profileScope.source.override",
  live: "profileScope.source.live",
  last_seen: "profileScope.source.last_seen",
  assumed: "profileScope.source.assumed",
};

export function ProfileScopeSidebar({
  search,
  onPatch,
  showLayer,
  prefs,
}: {
  search: ProfilesSearch;
  onPatch: (patch: Partial<ProfilesSearch>) => void;
  showLayer: boolean;
  prefs: SidebarPrefs;
}) {
  const { t } = useTranslation();
  const printers = usePrinters();
  const [qDraft, setQDraft] = useState(search.q ?? "");

  // Default to the first registered printer (also replaces a stale id), written into the URL.
  const firstPrinterId = printers.data?.[0]?.id;
  useEffect(() => {
    const known = printers.data?.some((p) => p.id === search.printer) ?? false;
    if (firstPrinterId != null && (search.printer == null || !known)) onPatch({ printer: firstPrinterId });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search.printer, firstPrinterId, printers.data]);

  // 250 ms debounce into `q`. URL -> draft only when the URL differs from
  // both the draft and the last value we sent, so our own in-flight write
  // (or a stale echo of it) can't clobber newer typing.
  const lastSentQ = useRef(search.q ?? "");
  useEffect(() => {
    if ((search.q ?? "") === qDraft) return;
    const timer = setTimeout(() => {
      lastSentQ.current = qDraft.trim() ? qDraft : "";
      onPatch({ q: qDraft.trim() ? qDraft : undefined });
    }, 250);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [qDraft]);
  useEffect(() => {
    const urlQ = search.q ?? "";
    if (urlQ === qDraft || urlQ === lastSentQ.current) return;
    lastSentQ.current = urlQ;
    setQDraft(urlQ);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search.q]);

  // Light probes: the server-resolved nozzle, and the layer heights on offer.
  const scope = { printerId: search.printer, nozzle: search.nozzle };
  const resolved = useProfileList("printer", scope, { full: false });
  const processes = useProfileList("process", scope, { full: false });
  const nozzle = resolved.data?.nozzle_mm ?? search.nozzle ?? null;
  const source: NozzleSource | null = search.nozzle != null ? "override" : (resolved.data?.nozzle_source ?? null);
  const nozzleOptions = [...new Set([...NOZZLES, ...(nozzle != null ? [nozzle] : [])])].sort((a, b) => a - b);
  const layers = [
    ...new Set((processes.data?.items ?? []).map((p) => p.layer_height_mm).filter((l): l is number => l != null)),
  ].sort((a, b) => a - b);
  if (search.layer != null && !layers.includes(search.layer)) layers.push(search.layer);

  const sections: SidebarSection[] = [
    {
      id: "printer",
      label: t("profileScope.printer"),
      icon: PrinterIcon,
      items: (printers.data ?? []).map((p) => ({
        id: String(p.id),
        label: p.name,
        active: search.printer === p.id,
        onSelect: () => onPatch({ printer: p.id, nozzle: undefined }),
      })),
    },
    {
      id: "nozzle",
      label: t("profileScope.nozzle"),
      icon: CircleDotIcon,
      items: [
        {
          id: "auto",
          label: nozzle != null ? t("profileScope.autoMm", { nozzle }) : t("profileScope.auto"),
          active: search.nozzle == null,
          onSelect: () => onPatch({ nozzle: undefined }),
        },
        ...nozzleOptions.map((n) => ({
          id: String(n),
          label: `${n} mm`,
          active: search.nozzle === n,
          onSelect: () => onPatch({ nozzle: n }),
        })),
      ],
      children: source ? (
        <div className="px-2 pt-1">
          <Badge variant="outline" data-testid="nozzle-source">
            {t(SOURCE_KEY[source])}
          </Badge>
        </div>
      ) : null,
    },
    {
      id: "layer",
      label: t("profileScope.layerHeight"),
      icon: LayersIcon,
      hidden: !showLayer,
      items: [
        { id: "any", label: t("profileScope.any"), active: search.layer == null, onSelect: () => onPatch({ layer: undefined }) },
        ...layers.map((l) => ({ id: String(l), label: `${l} mm`, active: search.layer === l, onSelect: () => onPatch({ layer: l }) })),
      ],
    },
    {
      id: "search",
      label: t("profileScope.search"),
      icon: SearchIcon,
      children: (
        <div className="px-1 pb-1">
          <Input
            id="scope-q"
            type="search"
            aria-label={t("profileScope.search")}
            placeholder={t("profileScope.searchByName")}
            value={qDraft}
            onChange={(e) => setQDraft(e.target.value)}
          />
        </div>
      ),
    },
  ];

  return (
    <FilterSidebar
      sections={sections}
      prefs={prefs}
      ariaLabel={t("profileScope.filters")}
      collapseLabel={t("profileScope.collapse")}
      expandLabel={t("profileScope.expand")}
      resizeLabel={t("profileScope.resize")}
      className="h-full"
    />
  );
}

/** "Showing N of M" + the "Show incompatible" switch shared by each tab header. */
export function ScopeHeader({
  shown,
  total,
  all,
  onAll,
  idPrefix,
}: {
  shown: number;
  /** Omit when the backend can't report an unscoped total. */
  total?: number;
  all?: boolean;
  /** Omit to hide the switch (pipelines have no "show all"). */
  onAll?: (all: boolean) => void;
  idPrefix: string;
}) {
  const { t } = useTranslation();
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
      <span data-testid={`${idPrefix}-count`}>
        {total != null ? t("profileScope.showingOf", { shown, total }) : t("profileScope.showing", { shown })}
      </span>
      {onAll ? (
        <SwitchRow id={`${idPrefix}-all`} label={t("profileScope.showIncompatible")} checked={all ?? false} onCheckedChange={onAll} />
      ) : null}
    </div>
  );
}

/** Why a row is dimmed, or "Any printer" for universal rows. */
export function ScopeBadges({ universal, reason }: { universal: boolean; reason?: string | null }) {
  const { t } = useTranslation();
  return (
    <>
      {universal ? <Badge variant="secondary">{t("profileScope.anyPrinter")}</Badge> : null}
      {reason ? <Badge variant="destructive">{reason}</Badge> : null}
    </>
  );
}
