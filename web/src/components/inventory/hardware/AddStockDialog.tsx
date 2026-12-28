import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useSaveStock } from "@/api/hardwareStock";
import { useLocations } from "@/api/spoolAdmin";
import type { HardwareOut, HardwareStockEntryIn } from "@/api/types";
import { EditDialog, type Field } from "@/components/guide-editor/fields";
import { orNull } from "@/components/guide-editor/items";
import { failure, makerName } from "@/lib/hardware";

/** Bought or found some: adds to the maker's row, making it if needed. */
export function AddStockDialog({ hardware, onClose }: { hardware: HardwareOut; onClose: () => void }) {
  const { t } = useTranslation();
  const save = useSaveStock();
  const locations = useLocations();
  const label = (key: string) => t(`hardwarePage.field.${key}`);

  const fields = (values: Record<string, string>): Field[] => [
    {
      key: "maker",
      label: label("maker"),
      type: "select",
      options: [
        { value: "", label: makerName(t, null) },
        ...hardware.sources.map((s) => ({ value: String(s.id), label: makerName(t, s) })),
        { value: "new", label: t("hardwarePage.newMaker") },
      ],
    },
    ...(values.maker === "new"
      ? [
          { key: "brand", label: label("brand"), maxLength: 128 },
          { key: "part_number", label: label("part_number"), maxLength: 100 },
        ]
      : []),
    { key: "quantity", label: label("amount"), type: "number", required: true },
    { key: "unit_cost", label: label("price"), type: "number" },
    {
      key: "location",
      label: label("location"),
      type: "select",
      options: [{ value: "", label: "–" }, ...(locations.data ?? []).map((l) => ({ value: String(l.id), label: l.name }))],
    },
    { key: "notes", label: label("notes"), maxLength: 500 },
  ];

  return (
    <EditDialog
      title={t("hardwarePage.addStock")}
      description={hardware.name}
      fields={fields}
      initial={{ maker: "", brand: "", part_number: "", quantity: "", unit_cost: "", location: "", notes: "" }}
      submitLabel={t("common.add")}
      busy={save.isPending}
      onClose={onClose}
      onSubmit={async (values) => {
        const amount = Number(values.quantity.replace(",", "."));
        if (!(amount > 0)) return t("hardwarePage.badAmount");
        const price = values.unit_cost.trim() ? Number(values.unit_cost.replace(",", ".")) : null;
        if (price !== null && !(price >= 0)) return t("hardwarePage.badPrice");
        const entry: HardwareStockEntryIn = { hardware_id: hardware.id, add: amount };
        if (values.maker === "new") {
          if (!values.brand.trim() && !values.part_number.trim()) return t("hardwarePage.makerNeeded");
          Object.assign(entry, { brand: orNull(values.brand), part_number: orNull(values.part_number) });
        } else if (values.maker) entry.source_id = Number(values.maker);
        if (price !== null) entry.unit_cost = price;
        if (values.location) entry.location_id = Number(values.location);
        if (values.notes.trim()) entry.notes = values.notes.trim();
        try {
          const result = await save.mutateAsync(entry);
          if (result.status !== "saved") return result.error?.message ?? t("hardwarePage.saveFailed");
          toast.success(t("hardwarePage.added", { name: hardware.name }));
        } catch (error) {
          return failure(error, t("hardwarePage.saveFailed"));
        }
      }}
    />
  );
}
