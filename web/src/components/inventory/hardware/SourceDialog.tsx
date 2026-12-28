import { useTranslation } from "react-i18next";

import { useSaveSource } from "@/api/hardware";
import type { HardwareSource, HardwareSourceIn } from "@/api/types";
import { EditDialog } from "@/components/guide-editor/fields";
import { orNull } from "@/components/guide-editor/items";
import { failure } from "@/lib/hardware";

export function SourceDialog({
  hardwareId,
  source,
  onClose,
  onSaved,
}: {
  hardwareId: number;
  source: HardwareSource | null;
  onClose: () => void;
  onSaved?: (source: HardwareSource) => void;
}) {
  const { t } = useTranslation();
  const save = useSaveSource(hardwareId);
  const label = (key: string) => t(`hardwarePage.field.${key}`);
  return (
    <EditDialog
      title={t(source ? "hardwarePage.editMaker" : "hardwarePage.addMaker")}
      fields={[
        { key: "brand", label: label("brand"), maxLength: 128 },
        { key: "part_number", label: label("part_number"), maxLength: 100 },
        { key: "hole_mm", label: label("hole_mm"), type: "number" },
        { key: "url", label: label("url"), maxLength: 2000 },
        { key: "notes", label: label("notes"), maxLength: 2000 },
      ]}
      initial={{
        brand: source?.brand ?? "",
        part_number: source?.part_number ?? "",
        hole_mm: source?.hole_mm != null ? String(source.hole_mm) : "",
        url: source?.url ?? "",
        notes: source?.notes ?? "",
      }}
      submitLabel={source ? t("common.save") : t("common.add")}
      busy={save.isPending}
      onClose={onClose}
      onSubmit={async (values, touched) => {
        if (!values.brand.trim() && !values.part_number.trim()) return t("hardwarePage.makerNeeded");
        const hole = values.hole_mm.trim() ? Number(values.hole_mm.replace(",", ".")) : null;
        if (hole !== null && !(hole > 0)) return t("hardwarePage.badHole");
        const all: HardwareSourceIn = {
          brand: values.brand.trim(),
          part_number: orNull(values.part_number),
          hole_mm: hole,
          url: orNull(values.url),
          notes: orNull(values.notes),
        };
        // Only what was changed: someone else may have changed the rest.
        const body = source ? Object.fromEntries(Object.entries(all).filter(([k]) => touched.has(k))) : all;
        try {
          const saved = await save.mutateAsync({ ...body, id: source?.id });
          onSaved?.(saved);
        } catch (error) {
          return failure(error, t("hardwarePage.saveFailed"));
        }
      }}
    />
  );
}
