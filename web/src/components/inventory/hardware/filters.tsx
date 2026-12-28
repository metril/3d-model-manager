import { useTranslation } from "react-i18next";

import type { HardwareCategory } from "@/api/types";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";
import { cn } from "@/lib/utils";

const CATEGORIES: HardwareCategory[] = ["screw", "nut", "washer", "insert", "standoff", "magnet", "bearing"];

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
