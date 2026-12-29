/** The catalogue's filters, in the sidebar the library uses. */
import { BoltIcon, BoxIcon, RulerIcon, ShapesIcon, SplineIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useHardwareKinds } from "@/api/hardware";
import type { HardwareCategory, HardwareKindCount } from "@/api/types";
import { FilterSidebar, type SidebarSection } from "@/components/ui/filter-sidebar";
import { FilterInput, FilterSelect } from "@/components/ui/filter-select";
import type { SidebarPrefs } from "@/hooks/useSidebarPrefs";
import { filtersOn, parseLength, type HardwareSearch } from "@/pages/hardwareSearch";
import { kindKey, readKind } from "./kindKey";

/** What each category's "head or style" can be. */
const VARIANTS: Partial<Record<HardwareCategory, string[]>> = {
  screw: ["socket", "button", "countersunk", "pan", "hex", "set", "cheese", "low_profile", "flange", "button_flange", "thumb", "shoulder"],
  nut: ["hex", "lock", "square", "square_thin", "flange", "t_slot"],
  washer: ["flat", "large", "spring"],
  insert: ["heat_set", "wood"],
  rivet: ["dome", "countersunk", "large"],
};

type LengthDraft = readonly [value: string, change: (value: string) => void, ...unknown[]];

export function CatalogueSidebar({ search, onSearch, from, to, threads, kinds: counted, prefs, className }: {
  search: HardwareSearch;
  onSearch: (patch: Partial<HardwareSearch>) => void;
  /** The lengths as typed. Kept by the page: closing the phone's sheet must not lose one. */
  from: LengthDraft;
  to: LengthDraft;
  threads: string[];
  /** Under this search; all those held until it answers. */
  kinds?: HardwareKindCount[];
  prefs: SidebarPrefs;
  className?: string;
}) {
  const { t } = useTranslation();
  const chosen = readKind(search.kind);
  const current = chosen && kindKey(chosen);
  const held = useHardwareKinds().data;
  const kinds = counted ?? held ?? [];
  const variants = chosen ? (VARIANTS[chosen.category] ?? []) : [...new Set(Object.values(VARIANTS).flat())];
  const pick = (label: string, value: string | undefined, options: [string, string][], change: (v?: string) => void, any = t("hardwarePage.anyOption")) => {
    // The chosen one stays offered when nothing matches it any more.
    const offered: [string, string][] = value && !options.some(([v]) => v === value) ? [...options, [value, t(`guideEditor.option.${value}`, value)]] : options;
    return <FilterSelect label={label} value={value ?? ""} disabled={!offered.length} onChange={(v) => change(v || undefined)} options={[["", any], ...offered]} />;
  };
  const side = (label: string, placeholder: string, [value, change]: LengthDraft) => ({ label, placeholder, value, invalid: parseLength(value) === null, onChange: (v: string) => change(v.replace(",", ".")) });
  const named = (k: { category: HardwareCategory; kind?: string | null }) => k.kind ?? t(`guideEditor.option.${k.category}`);
  const sections: SidebarSection[] = [
    {
      id: "kind", label: t("guideEditor.spec.kind"), icon: ShapesIcon,
      children: (
        <FilterSelect
          label={t("guideEditor.spec.kind")}
          value={current ?? ""}
          onChange={(v) => onSearch({ kind: v || undefined, head: undefined })}
          options={[
            ["", `${t("hardwarePage.anyKind")} (${kinds.reduce((n, k) => n + k.count, 0)})`],
            ...kinds.map((k): [string, string] => [kindKey(k), `${named(k)} (${k.count})`]),
            ...(chosen && !kinds.some((k) => kindKey(k) === current) ? [[current!, `${named(chosen)} (0)`] as [string, string]] : []),
          ]}
        />
      ),
    },
    { id: "thread", label: t("guideEditor.spec.thread"), icon: SplineIcon, children: pick(t("guideEditor.spec.thread"), search.thread, threads.map((x) => [x, x]), (thread) => onSearch({ thread })) },
    { id: "head", label: t("hardwarePage.headStyle"), icon: BoltIcon, children: pick(t("hardwarePage.headStyle"), search.head, variants.map((x) => [x, t(`guideEditor.option.${x}`, x)]), (head) => onSearch({ head })) },
    {
      id: "length", label: t("hardwarePage.lengthMm"), icon: RulerIcon,
      children: <div className="grid grid-cols-2 gap-2 px-2"><FilterInput {...side(t("hardwarePage.lengthFrom"), t("hardwarePage.min"), from)} /><FilterInput {...side(t("hardwarePage.lengthTo"), t("hardwarePage.max"), to)} /></div>,
    },
    { id: "stock", label: t("hardwarePage.stockFilter"), icon: BoxIcon, children: pick(t("hardwarePage.stockFilter"), search.mine ? "mine" : undefined, [["mine", t("hardwarePage.inMyStock")]], (v) => onSearch({ mine: !!v || undefined }), t("hardwarePage.allParts")) },
  ];
  return (
    <FilterSidebar title={t("library.filters")} fields filtersOn={filtersOn(search)} sections={sections} prefs={prefs} ariaLabel={t("library.filters")} collapseLabel={t("library.collapseFilters")} expandLabel={t("library.expandFilters")} resizeLabel={t("library.resizeFilters")} className={className} />
  );
}
