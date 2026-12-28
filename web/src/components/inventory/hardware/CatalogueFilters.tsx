/** The catalogue's search and filters, and its kinds beside the list. */
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { useHardwareKinds } from "@/api/hardware";
import type { HardwareCategory, HardwareKindCount } from "@/api/types";
import { COMPACT } from "@/components/guide-editor/fields";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";
import { cn } from "@/lib/utils";
import { parseLength, type HardwareSearch } from "@/pages/hardwareSearch";
import { KindSelect, SearchFilter } from "./filters";
import { kindKey, readKind } from "./kindKey";

/** What each category's "head or style" can be. */
const VARIANTS: Partial<Record<HardwareCategory, string[]>> = {
  screw: ["socket", "button", "countersunk", "pan", "hex", "set", "cheese", "low_profile", "flange", "button_flange", "thumb", "shoulder"],
  nut: ["hex", "lock", "square", "square_thin", "flange", "t_slot"],
  washer: ["flat", "large", "spring"],
  insert: ["heat_set", "wood"],
  rivet: ["dome", "countersunk", "large"],
};

/** A field that writes to the address a moment after typing stops. */
function useDraft(value: string | undefined, commit: (value: string | undefined) => void) {
  const [state, setState] = useState({ draft: value ?? "", seen: value, sent: value });
  // Changed from outside (back, a link): show that; our own echo is left alone.
  if (state.seen !== value) setState({ draft: state.sent === value ? state.draft : (value ?? ""), seen: value, sent: value });
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const set = (draft: string) => {
    const sent = draft.trim() || undefined;
    setState((old) => ({ ...old, draft }));
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      setState((old) => ({ ...old, sent }));
      commit(sent);
    }, 300);
  };
  return [state.draft, set] as const;
}

export function CatalogueFilters({
  search,
  onSearch,
  threads,
  kinds,
}: {
  search: HardwareSearch;
  onSearch: (patch: Partial<HardwareSearch>) => void;
  threads: string[];
  kinds?: HardwareKindCount[];
}) {
  const { t } = useTranslation();
  const kind = readKind(search.kind);
  const [q, setQ] = useDraft(search.q, (q) => onSearch({ q }));
  const [from, setFrom] = useDraft(search.from, (from) => onSearch({ from }));
  const [to, setTo] = useDraft(search.to, (to) => onSearch({ to }));
  const variants = kind ? (VARIANTS[kind.category] ?? []) : [...new Set(Object.values(VARIANTS).flat())];
  // The chosen one stays offered when nothing matches it any more.
  const offered = (list: string[], chosen: string | undefined) => (chosen && !list.includes(chosen) ? [...list, chosen] : list);
  const select = (id: string, label: string, value: string | undefined, options: string[], name: (o: string) => string, change: (v?: string) => void) => (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <select id={id} className={cn(nativeSelectClass, COMPACT)} value={value ?? ""} disabled={!options.length} onChange={(e) => change(e.target.value || undefined)}>
        <option value="">{t("hardwarePage.anyOption")}</option>
        {options.map((o) => (
          <option key={o} value={o}>
            {name(o)}
          </option>
        ))}
      </select>
    </div>
  );
  const length = (id: string, label: string, value: string, change: (v: string) => void) => (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Input id={id} inputMode="decimal" className={cn(COMPACT, "tabular-nums")} maxLength={12} placeholder="mm" aria-invalid={parseLength(value) === null || undefined} value={value} onChange={(e) => change(e.target.value.replace(",", "."))} />
    </div>
  );
  return (
    <>
      {/* What of this stays in view depends on the room: see `.hw-filters`. */}
      <div className="hw-search">
        <SearchFilter value={q} onChange={setQ} />
      </div>
      <div className="hw-rest flex flex-wrap items-end gap-x-3 gap-y-2">
        <div className="flex w-full flex-col gap-1.5 @2xl:hidden">
          <Label htmlFor="hardware-category">{t("guideEditor.spec.category")}</Label>
          <KindSelect id="hardware-category" counted={kinds} value={kind} onChange={(v) => onSearch({ kind: v && kindKey(v), head: undefined })} />
      </div>
        {select("hardware-thread", t("guideEditor.spec.thread"), search.thread, offered(threads, search.thread), String, (thread) => onSearch({ thread }))}
        {select("hardware-head", t("hardwarePage.headStyle"), search.head, offered(variants, search.head), (o) => t(`guideEditor.option.${o}`, o), (head) => onSearch({ head }))}
        {length("hardware-from", t("hardwarePage.lengthFrom"), from, setFrom)}
        {length("hardware-to", t("hardwarePage.lengthTo"), to, setTo)}
        <label className="flex h-8 items-center gap-2 text-sm">
          <Checkbox checked={!!search.mine} onCheckedChange={(v) => onSearch({ mine: v === true || undefined })} />
          {t("hardwarePage.inMyStock")}
        </label>
      </div>
    </>
  );
}

/** The kinds held, each with how many the search matches; a dropdown stands in when narrow. */
export function KindNav({
  value,
  counted,
  onChange,
  style,
}: {
  value: string | undefined;
  counted?: HardwareKindCount[];
  onChange: (value: string | undefined) => void;
  style?: React.CSSProperties;
}) {
  const { t } = useTranslation();
  const held = useHardwareKinds().data;
  const kinds = counted ?? held ?? [];
  const chosen = readKind(value);
  const current = chosen && kindKey(chosen);
  const items = [
    { key: undefined, name: t("hardwarePage.anyKind"), count: kinds.reduce((n, k) => n + k.count, 0) },
    ...kinds.map((k) => ({ key: kindKey(k), name: k.kind ?? t(`guideEditor.option.${k.category}`), count: k.count })),
  ];
  return (
    <nav aria-label={t("hardwarePage.kinds")} style={style} className="sticky -m-1 hidden flex-col gap-0.5 self-start overflow-y-auto p-1 @2xl:flex">
      {items.map((k) => (
        <button
          key={k.key ?? ""}
          type="button"
          aria-current={k.key === current ? "true" : undefined}
          // None under this search: there, only fainter, so the list does not move.
          className={cn(
            "flex min-h-8 shrink-0 items-center justify-between gap-2 rounded-lg px-2 py-1 text-left text-sm outline-none hover:bg-foreground/8 focus-visible:ring-3 focus-visible:ring-ring/50 aria-current:bg-primary/15",
            !k.count && "text-muted-foreground",
          )}
          onClick={() => onChange(k.key)}
        >
          <span className="min-w-0 break-words">{k.name}</span>
          <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{k.count}</span>
        </button>
      ))}
    </nav>
  );
}
