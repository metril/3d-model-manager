import { useTranslation } from "react-i18next";

import { Checkbox } from "@/components/ui/checkbox";

export function StepTick({
  title,
  checked,
  disabled,
  onChange,
}: {
  title: string;
  checked: boolean;
  disabled: boolean;
  onChange: (done: boolean) => void;
}) {
  const { t } = useTranslation();
  return (
    <Checkbox
      aria-label={t("guidePage.stepDone", { name: title })}
      checked={checked}
      disabled={disabled}
      onCheckedChange={(done) => onChange(done === true)}
    />
  );
}
