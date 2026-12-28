import { useTranslation } from "react-i18next";

import { useHardwareKinds, type KindFilterValue } from "@/api/hardware";
import type { HardwareCategory } from "@/api/types";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";
import { CATEGORIES } from "@/lib/hardware";
import { cn } from "@/lib/utils";

export function SearchFilter({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const { t } = useTranslation();
  return (
    <div className="flex w-full flex-col gap-1.5 @md:w-48">
      <Label htmlFor="hardware-search">{t("hardwarePage.search")}</Label>
      <Input id="hardware-search" className="w-full" maxLength={200} placeholder="M3 x 8" value={value} onChange={(e) => onChange(e.target.value)} />
    </div>
  );
}

export function CategoryFilter({ value, onChange }: { value: HardwareCategory | undefined; onChange: (value: HardwareCategory | undefined) => void }) {
  const { t } = useTranslation();
  return (
    <div className="flex w-full flex-col gap-1.5 @md:w-40">
      <Label htmlFor="hardware-category">{t("guideEditor.spec.category")}</Label>
      <select
        id="hardware-category"
        className={cn(nativeSelectClass, "w-full")}
        value={value ?? ""}
        onChange={(e) => onChange((e.target.value || undefined) as HardwareCategory | undefined)}
      >
        <option value="">{t("hardwarePage.anyKind")}</option>
        {CATEGORIES.map((c) => (
          <option key={c} value={c}>
            {t(`guideEditor.option.${c}`)}
          </option>
        ))}
      </select>
    </div>
  );
}

const key = (v: { category: string; kind?: string | null }) => (v.kind ? `${v.category}:${v.kind}` : v.category);

/** The kinds the catalogue holds, own ones too, each with its count. */
export function KindSelect({
  value,
  onChange,
  className,
  ...props
}: {
  value: KindFilterValue | undefined;
  onChange: (value: KindFilterValue | undefined) => void;
  className?: string;
  id?: string;
  "aria-label"?: string;
  onKeyDown?: (event: React.KeyboardEvent) => void;
}) {
  const { t } = useTranslation();
  const kinds = useHardwareKinds().data ?? [];
  // The chosen one stays offered when its last entry goes.
  const shown = value && !kinds.some((k) => key(k) === key(value)) ? [...kinds, { ...value, kind: value.kind ?? null, count: 0 }] : kinds;
  return (
    <select
      {...props}
      className={cn(nativeSelectClass, "w-full", className)}
      value={value ? key(value) : ""}
      onChange={(e) => onChange(shown.find((k) => key(k) === e.target.value))}
    >
      <option value="">{t("hardwarePage.anyKind")}</option>
      {shown.map((k) => (
        <option key={key(k)} value={key(k)}>
          {`${k.kind ?? t(`guideEditor.option.${k.category}`)} (${k.count})`}
        </option>
      ))}
    </select>
  );
}
