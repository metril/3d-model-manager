/** A new catalogue entry: the fields follow the category. The server names it.
 * Files may be attached at once; the entry is saved first. */
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { putHardwareFile, useAddHardware, useHardwareKinds, useUpdateHardware } from "@/api/hardware";
import type { HardwareCategory, HardwareOut, HardwareSpec } from "@/api/types";
import { FileDrop } from "@/components/inventory/hardware/FileDrop";
import { Button } from "@/components/ui/button";
import { CATEGORIES, failure } from "@/lib/hardware";
import { EditDialog, type Field } from "./fields";
import { orNull } from "./items";

const OPTIONS = {
  head: ["socket", "button", "countersunk", "pan", "hex", "set", "cheese", "low_profile", "flange", "button_flange", "thumb", "shoulder"],
  nut: ["hex", "lock", "square", "square_thin", "flange", "t_slot"],
  washer: ["flat", "large", "spring"],
  insert: ["heat_set", "wood"],
  rivet: ["dome", "countersunk", "large"],
  ends: ["male_female", "female_female"],
  shape: ["disc", "block"],
};
/** What the form has no field for: kept as it was. All else is as typed. */
const UNASKED = ["finish", "drive", "self_tapping", "grade"];
/** Form keys that are `head` or `style` in the spec. */
const SPEC_NAME: Record<string, string> = { nut: "style", washer: "style", insert: "style", rivet: "head" };

type Kind = keyof typeof OPTIONS | "text" | "number" | "optional";

const numbers = (...keys: string[]) => keys.map((k): [string, Kind] => [k, "number"]);

/** The fields of each category; other kinds than text and numbers pick from `OPTIONS`. */
function specFields(values: Record<string, string>): [string, Kind][] {
  switch (values.category as HardwareCategory) {
    case "screw":
      return [
        ["head", "head"],
        ["thread", "text"],
        ...numbers("length"),
        ...(values.head === "shoulder" ? numbers("shoulder_diameter", "shoulder_length") : []),
      ];
    case "nut":
      return [["nut", "nut"], ["thread", "text"]];
    case "washer":
      return [["washer", "washer"], ["thread", "text"]];
    case "insert":
      return [["insert", "insert"], ["thread", "text"], ...numbers("length", "outside_diameter")];
    case "standoff":
      return [["ends", "ends"], ["thread", "text"], ...numbers("length")];
    case "magnet":
      return [["shape", "shape"], ...numbers(...(values.shape === "block" ? ["length", "width"] : ["diameter"]), "thickness")];
    case "bearing":
      return [["code", "text"], ...numbers("bore", "outside_diameter", "width")];
    case "threaded_rod":
      return [["thread", "text"], ...numbers("length")];
    case "pin":
      return numbers("diameter", "length");
    case "spring":
      return [...numbers("outside_diameter", "wire", "length"), ["rate", "optional"]];
    case "o_ring":
      return numbers("inside_diameter", "section");
    case "rivet":
      return [["rivet", "rivet"], ...numbers("diameter", "length")];
    case "spacer":
      return numbers("inside_diameter", "outside_diameter", "length");
    case "custom":
      return [["kind", "text"], ["label", "text"], ["size_x", "optional"], ["size_y", "optional"], ["size_z", "optional"], ["fields", "text"]];
  }
}

const number = (text: string | undefined) => Number((text ?? "").trim().replace(",", "."));

/** "name: value; name: value" of a custom entry. */
function readFields(text: string): Record<string, string | number> | null {
  const pairs = text
    .split(";")
    .map((part) => {
      const at = part.indexOf(":");
      return at < 0 ? [part.trim(), ""] : [part.slice(0, at).trim(), part.slice(at + 1).trim()];
    })
    .filter(([name]) => name);
  return pairs.length
    ? Object.fromEntries(pairs.map(([name, value]) => [name, value !== "" && Number.isFinite(Number(value)) ? Number(value) : value]))
    : null;
}

function toSpec(values: Record<string, string>): HardwareSpec {
  const spec: Record<string, unknown> = { category: values.category };
  for (const [key, type] of specFields(values)) {
    if (key.startsWith("size_") || key === "fields") continue;
    const text = (values[key] ?? "").trim();
    if (!text && (type === "optional" || key === "label")) continue;
    spec[SPEC_NAME[key] ?? key] = type === "number" || type === "optional" ? number(text) : text;
  }
  if (values.category === "custom") {
    if (values.size_x?.trim()) spec.size = [number(values.size_x), number(values.size_y), number(values.size_z)];
    const fields = readFields(values.fields ?? "");
    if (fields) spec.fields = fields;
  }
  if (values.material?.trim()) spec.material = values.material.trim();
  return spec as unknown as HardwareSpec;
}

/** The form's values of a spec, whole or as far as it was understood. */
function specValues(spec: object): Record<string, string> {
  const values: Record<string, string> = {};
  const category = (spec as { category?: string }).category;
  for (const [key, value] of Object.entries(spec)) {
    if (value == null) continue;
    if (key === "size" && Array.isArray(value)) {
      [values.size_x, values.size_y, values.size_z] = value.map(String);
    } else if (key === "fields") {
      values.fields = Object.entries(value as object).map(([k, v]) => `${k}: ${v}`).join("; ");
    } else {
      const form = Object.keys(SPEC_NAME).find((k) => k === category && SPEC_NAME[k] === key);
      values[form ?? key] = String(value);
    }
  }
  return values;
}

export function NewHardwareDialog({
  onClose,
  onAdded,
  editing,
  start,
}: {
  onClose: () => void;
  onAdded?: (hardware: HardwareOut) => void;
  /** An entry to change instead of adding one. */
  editing?: HardwareOut;
  /** What was understood of a typed part. */
  start?: object | null;
}) {
  const { t } = useTranslation();
  const add = useAddHardware();
  const update = useUpdateHardware();
  const kinds = useHardwareKinds();
  const [files, setFiles] = useState<File[]>([]);
  const [sending, setSending] = useState<{ name: string; percent: number } | null>(null);
  /** Saved already: a failed file is retried without adding the entry twice. */
  const [saved, setSaved] = useState<HardwareOut | null>(null);
  /** Given once: the form closes itself before the next render. */
  const given = useRef(false);
  const give = (entry: HardwareOut) => {
    if (!given.current) onAdded?.(entry);
    given.current = true;
  };
  const label = (key: string) => t(`guideEditor.spec.${key}`);
  const option = (value: string) => ({ value, label: t(`guideEditor.option.${value}`) });
  const usedKinds = (kinds.data ?? []).flatMap((k) => (k.kind ? [k.kind] : []));

  const fields = (values: Record<string, string>): Field[] => [
    { key: "category", label: label("category"), type: "select", options: CATEGORIES.map(option) },
    ...specFields(values).map<Field>(([key, type]) => {
      if (type === "text" || type === "number" || type === "optional") {
        return {
          key,
          label: label(key),
          type: type === "text" ? "text" : "number",
          required: type === "number" || key === "kind",
          ...(key === "kind" && { list: usedKinds, maxLength: 40 }),
          ...(key === "label" && { maxLength: 80 }),
          ...(key === "fields" && { placeholder: t("guideEditor.fieldsHint") }),
        };
      }
      return { key, label: label(key), type: "select", options: OPTIONS[type].map(option) };
    }),
    { key: "material", label: label("material"), maxLength: 40 },
    // Makers of an existing entry have their own list.
    ...(editing
      ? [{ key: "notes", label: t("hardwarePage.field.notes"), maxLength: 2000 }]
      : [
          { key: "brand", label: label("brand"), maxLength: 128 },
          { key: "part_number", label: label("part_number"), maxLength: 100 },
        ]),
  ];

  async function attach(entry: HardwareOut) {
    let left = files;
    try {
      while (left.length) {
        const { name } = left[0]!;
        setSending({ name, percent: 0 });
        await putHardwareFile(entry.id, left[0]!, null, (f) => setSending({ name, percent: Math.round(f * 100) }));
        left = left.slice(1);
        setFiles(left);
      }
    } catch (error) {
      // An entry that was there already, and is someone else's.
      if (!(error instanceof ApiError && error.status === 403)) throw error;
      toast.message(t("hardwarePage.filesNotYours", { name: entry.name }));
    } finally {
      setSending(null);
    }
  }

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
        insert: "heat_set",
        rivet: "dome",
        ends: "male_female",
        shape: "disc",
        ...(start && specValues(start)),
        ...(editing && { ...specValues(editing.spec), notes: editing.notes ?? "" }),
      }}
      submitLabel={saved ? t("common.retry") : editing ? t("common.save") : t("common.add")}
      busy={add.isPending || update.isPending || sending !== null}
      onClose={() => {
        // The entry stays, whatever became of its files.
        if (saved) give(saved);
        onClose();
      }}
      extra={
        !editing && (
          <div className="grid min-w-0 gap-1.5">
            <span className="text-muted-foreground">{t("hardwarePage.files")}</span>
            <FileDrop disabled={sending !== null} onFiles={(more) => setFiles((f) => [...f.filter((x) => !more.some((m) => m.name === x.name)), ...more])} />
            {files.length > 0 && (
              <ul>
                {files.map((f) => (
                  <li key={f.name} className="flex items-center gap-2">
                    <span className="min-w-0 flex-1 break-all">{f.name}</span>
                    <Button type="button" variant="ghost" size="xs" aria-label={t("hardwarePage.removeNamed", { name: f.name })} disabled={sending !== null} onClick={() => setFiles((all) => all.filter((x) => x !== f))}>
                      {t("common.remove")}
                    </Button>
                  </li>
                ))}
              </ul>
            )}
            <span role="status" className="min-h-4 text-xs break-words text-muted-foreground">
              {sending ? t("hardwarePage.sending", sending) : t("hardwarePage.anyoneDownloads")}
            </span>
          </div>
        )
      }
      onSubmit={async (values) => {
        const missing = specFields(values).some(([key, type]) => type === "number" && !(number(values[key]) > 0));
        const size = [values.size_x, values.size_y, values.size_z];
        const halfSize = values.category === "custom" && size.some((v) => v?.trim()) && !size.every((v) => number(v) > 0);
        if (missing || halfSize) return t("guideEditor.sizesNeeded");
        try {
          if (editing) {
            const kept =
              values.category === editing.category
                ? Object.fromEntries(Object.entries(editing.spec).filter(([key]) => UNASKED.includes(key)))
                : {};
            await update.mutateAsync({
              id: editing.id,
              spec: { ...kept, ...toSpec(values) } as HardwareSpec,
              notes: orNull(values.notes),
            });
            return;
          }
          let entry = saved;
          if (!entry) {
            const result = await add.mutateAsync({
              spec: toSpec(values),
              brand: orNull(values.brand),
              part_number: orNull(values.part_number),
            });
            if (!result.item) return result.error ?? t("guideEditor.saveFailed");
            entry = result.item;
          }
          if (files.length) {
            setSaved(entry);
            await attach(entry);
          }
          give(entry);
        } catch (error) {
          return failure(error, t("guideEditor.saveFailed"));
        }
      }}
    />
  );
}
