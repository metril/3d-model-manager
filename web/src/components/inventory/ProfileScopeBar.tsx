/**
 * Filters of `/inventory/profiles`, in the sidebar the hardware catalogue uses.
 * State lives in the URL (`profilesSearch.ts`); the nozzle shown is
 * server-resolved (live -> last seen -> assumed) unless the user overrides it.
 */
import { CircleDotIcon, EyeIcon, LayersIcon, PrinterIcon, ShapesIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { usePrinters } from "@/api/printers";
import { useProfileList } from "@/api/slicing";
import type { NozzleSource } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { FilterSidebar, type SidebarSection } from "@/components/ui/filter-sidebar";
import { FilterSelect } from "@/components/ui/filter-select";
import type { SidebarPrefs } from "@/hooks/useSidebarPrefs";
import { profileFiltersOn, type ProfilesSearch } from "@/pages/profilesSearch";

const NOZZLES = [0.2, 0.4, 0.6, 0.8];
const SOURCE_KEY: Record<NozzleSource, string> = {
  override: "profileScope.source.override",
  live: "profileScope.source.live",
  last_seen: "profileScope.source.last_seen",
  assumed: "profileScope.source.assumed",
};
const KINDS = ["all", "printer", "process", "filament"] as const;

export function ProfileScopeSidebar({
  search,
  onPatch,
  showLayer,
  prefs,
  className,
}: {
  search: ProfilesSearch;
  onPatch: (patch: Partial<ProfilesSearch>) => void;
  showLayer: boolean;
  prefs: SidebarPrefs;
  className?: string;
}) {
  const { t } = useTranslation();
  const printers = usePrinters();
  const tab = search.tab ?? "profiles";

  // Light probes: what "Auto" resolves to, and the layer heights on offer.
  const resolved = useProfileList("printer", { printerId: search.printer }, { full: false });
  const processes = useProfileList("process", { printerId: search.printer, nozzle: search.nozzle }, { full: false });
  const auto = resolved.data?.nozzle_mm ?? null;
  const source: NozzleSource | null = search.nozzle != null ? "override" : (resolved.data?.nozzle_source ?? null);
  const nozzleOptions = [...new Set([...NOZZLES, ...[auto, search.nozzle].filter((n): n is number => n != null)])].sort((a, b) => a - b);
  const layers = [
    ...new Set((processes.data?.items ?? []).map((p) => p.layer_height_mm).filter((l): l is number => l != null)),
  ].sort((a, b) => a - b);
  if (search.layer != null && !layers.includes(search.layer)) layers.push(search.layer);

  const sections: SidebarSection[] = [
    {
      id: "kind",
      label: t("profileScope.profileType"),
      icon: ShapesIcon,
      hidden: tab !== "profiles",
      children: (
        <FilterSelect
          label={t("profileScope.profileType")}
          value={search.kind ?? ""}
          onChange={(v) => onPatch({ kind: (v || undefined) as ProfilesSearch["kind"] })}
          options={KINDS.map((k): [string, string] => [k === "all" ? "" : k, t(`profilesPage.kind.${k === "all" ? "any" : k}`)])}
        />
      ),
    },
    {
      id: "printer",
      label: t("profileScope.printer"),
      icon: PrinterIcon,
      children: (
        <FilterSelect
          label={t("profileScope.printer")}
          value={String(search.printer ?? "")}
          onChange={(v) => onPatch({ printer: Number(v), nozzle: undefined })}
          options={(printers.data ?? []).map((p): [string, string] => [String(p.id), p.name])}
          on={false}
        />
      ),
    },
    {
      id: "nozzle",
      label: t("profileScope.nozzle"),
      icon: CircleDotIcon,
      children: (
        <>
          <FilterSelect
            label={t("profileScope.nozzle")}
            value={search.nozzle == null ? "" : String(search.nozzle)}
            onChange={(v) => onPatch({ nozzle: v ? Number(v) : undefined })}
            options={[
              ["", auto != null ? t("profileScope.autoMm", { nozzle: auto }) : t("profileScope.auto")],
              ...nozzleOptions.map((n): [string, string] => [String(n), `${n} mm`]),
            ]}
          />
          <p data-testid="nozzle-source" className="mt-1 h-4 px-2 text-xs leading-4 whitespace-nowrap text-muted-foreground">
            {source ? t(SOURCE_KEY[source]) : ""}
          </p>
        </>
      ),
    },
    {
      id: "layer",
      label: t("profileScope.layerHeight"),
      icon: LayersIcon,
      hidden: !showLayer,
      children: (
        <FilterSelect
          label={t("profileScope.layerHeight")}
          value={search.layer == null ? "" : String(search.layer)}
          onChange={(v) => onPatch({ layer: v ? Number(v) : undefined })}
          options={[["", t("profileScope.any")], ...layers.map((l): [string, string] => [String(l), `${l} mm`])]}
        />
      ),
    },
    {
      id: "show",
      label: t("profileScope.show"),
      icon: EyeIcon,
      hidden: tab === "pipelines",
      children: (
        <FilterSelect
          label={t("profileScope.show")}
          value={search.all ? "all" : ""}
          onChange={(v) => onPatch({ all: v ? 1 : undefined })}
          options={[["", t("profileScope.compatibleOnly")], ["all", t("profileScope.showAll")]]}
        />
      ),
    },
  ];

  return (
    <FilterSidebar
      title={t("library.filters")}
      fields
      filtersOn={profileFiltersOn(search, showLayer)}
      sections={sections}
      prefs={prefs}
      ariaLabel={t("profileScope.filters")}
      collapseLabel={t("library.collapseFilters")}
      expandLabel={t("library.expandFilters")}
      resizeLabel={t("library.resizeFilters")}
      className={className}
    />
  );
}

/** The count on top of each tab's card. */
export function ScopeHeader({ shown, total, idPrefix }: {
  /** Omit until the list has arrived: the row stays, blank. */
  shown?: number;
  /** Omit when the backend can't report an unscoped total. */
  total?: number;
  idPrefix: string;
}) {
  const { t } = useTranslation();
  return (
    <div className="flex h-12 items-center rounded-t-xl border bg-card px-3 sm:px-4">
      <p data-testid={`${idPrefix}-count`} role="status" className="min-w-0 truncate text-sm font-semibold tabular-nums">
        {shown == null ? "" : total != null ? t("profileScope.showingOf", { shown, total }) : t("profileScope.showing", { shown })}
      </p>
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
