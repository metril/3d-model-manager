import type { ComponentProps } from "react";
import { useTranslation } from "react-i18next";

import type { HardwareSource } from "@/api/types";
import { nativeSelectClass } from "@/components/ui/native-select";
import { makerName } from "@/lib/hardware";
import { cn } from "@/lib/utils";

/** "Any", or one maker of a part. */
export function MakerSelect({
  sources,
  value,
  onChange,
  reason,
  className,
  disabled,
  ...props
}: Omit<ComponentProps<"select">, "value" | "onChange" | "children"> & {
  sources: HardwareSource[];
  value: number | null;
  onChange: (sourceId: number | null) => void;
  /** Why it is disabled. */
  reason?: string;
}) {
  const { t } = useTranslation();
  return (
    <select
      {...props}
      disabled={disabled}
      title={disabled ? reason : undefined}
      className={cn(nativeSelectClass, "w-full min-w-0 flex-1", className)}
      value={value ?? ""}
      onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)}
    >
      <option value="">{t("guideEditor.anyMaker")}</option>
      {sources.map((s) => (
        <option key={s.id} value={s.id}>
          {makerName(t, s)}
        </option>
      ))}
    </select>
  );
}
