/** A new catalogue entry: the fields follow the category. The server names it. */
import { useTranslation } from "react-i18next";

import { useAddHardware, useUpdateHardware } from "@/api/hardware";
import type { HardwareCategory, HardwareOut, HardwareSpec } from "@/api/types";
import { EditDialog, type Field } from "./fields";
import { orNull } from "./items";

const OPTIONS = {
  category: ["screw", "nut", "washer", "insert", "standoff", "magnet", "bearing"],
  head: ["socket", "button", "countersunk", "pan", "hex", "set"],
  nut: ["hex", "lock", "square", "square_thin", "flange", "t_slot"],
  washer: ["flat", "large", "spring"],
  ends: ["male_female", "female_female"],
  shape: ["disc", "block"],
};

/** The fields of each category; `select:list` picks from `OPTIONS`. */
function specFields(values: Record<string, string>): [string, keyof typeof OPTIONS | "text" | "number"][] {
  switch (values.category as HardwareCategory) {
    case "screw":
      return [["head", "head"], ["thread", "text"], ["length", "number"]];
    case "nut":
      return [["nut", "nut"], ["thread", "text"]];
    case "washer":
      return [["washer", "washer"], ["thread", "text"]];
    case "insert":
      return [["thread", "text"], ["length", "number"], ["outside_diameter", "number"]];
    case "standoff":
      return [["ends", "ends"], ["thread", "text"], ["length", "number"]];
    case "magnet":
      return [
        ["shape", "shape"],
        ...(values.shape === "block"
          ? ([["length", "number"], ["width", "number"]] as const)
          : ([["diameter", "number"]] as const)),
        ["thickness", "number"],
      ] as [string, "number"][];
    case "bearing":
      return [["code", "text"], ["bore", "number"], ["outside_diameter", "number"], ["width", "number"]];
  }
}

function toSpec(values: Record<string, string>): HardwareSpec {
  const spec: Record<string, unknown> = { category: values.category };
  for (const [key, type] of specFields(values)) {
    const name = key === "nut" || key === "washer" ? "style" : key;
    spec[name] = type === "number" ? Number(values[key]) : values[key].trim();
  }
  if (values.material?.trim()) spec.material = values.material.trim();
  return spec as unknown as HardwareSpec;
}

/** The form's values of an entry. */
function fromSpec(hardware: HardwareOut): Record<string, string> {
  const values: Record<string, string> = {};
  for (const [key, value] of Object.entries(hardware.spec)) {
    const name = key === "style" ? hardware.spec.category : key;
    if (value != null) values[name] = String(value);
  }
  values.notes = hardware.notes ?? "";
  return values;
}

export function NewHardwareDialog({
  onClose,
  onAdded,
  editing,
}: {
  onClose: () => void;
  onAdded?: (hardware: HardwareOut) => void;
  /** An entry to change instead of adding one. */
  editing?: HardwareOut;
}) {
  const { t } = useTranslation();
  const add = useAddHardware();
  const update = useUpdateHardware();
  const label = (key: string) => t(`guideEditor.spec.${key}`);
  const option = (value: string) => ({ value, label: t(`guideEditor.option.${value}`) });

  const fields = (values: Record<string, string>): Field[] => [
    { key: "category", label: label("category"), type: "select", options: OPTIONS.category.map(option) },
    ...specFields(values).map<Field>(([key, type]) =>
      type === "text" || type === "number"
        ? { key, label: label(key), type, required: true }
        : { key, label: label(key), type: "select", options: OPTIONS[type].map(option) },
    ),
    { key: "material", label: label("material"), maxLength: 40 },
    // Makers of an existing entry have their own list.
    ...(editing
      ? [{ key: "notes", label: t("hardwarePage.field.notes"), maxLength: 2000 }]
      : [
          { key: "brand", label: label("brand"), maxLength: 128 },
          { key: "part_number", label: label("part_number"), maxLength: 100 },
        ]),
  ];

  return (
    <EditDialog
      title={editing ? t("hardwarePage.editEntry") : t("guideEditor.newEntry")}
      description={editing ? editing.name : t("guideEditor.newEntryBody")}
      fields={fields}
      initial={{
        category: "screw",
        head: "socket",
        nut: "hex",
        washer: "flat",
        ends: "male_female",
        shape: "disc",
        ...(editing && fromSpec(editing)),
      }}
      submitLabel={editing ? t("common.save") : t("common.add")}
      busy={add.isPending || update.isPending}
      onClose={onClose}
      onSubmit={async (values) => {
        const missing = specFields(values).some(([key, type]) => type === "number" && !(Number(values[key]) > 0));
        if (missing) return t("guideEditor.sizesNeeded");
        try {
          if (editing) {
            // What the form has no field for (finish, drive, grade) stays.
            const kept = values.category === editing.category ? { ...editing.spec, material: null } : {};
            await update.mutateAsync({
              id: editing.id,
              spec: { ...kept, ...toSpec(values) } as HardwareSpec,
              notes: orNull(values.notes),
            });
            return;
          }
          const result = await add.mutateAsync({
            spec: toSpec(values),
            brand: orNull(values.brand),
            part_number: orNull(values.part_number),
          });
          if (!result.item) return result.error ?? t("guideEditor.saveFailed");
          onAdded?.(result.item);
        } catch (error) {
          return error instanceof Error ? error.message : t("guideEditor.saveFailed");
        }
      }}
    />
  );
}
