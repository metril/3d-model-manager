/** How each column of a plain list was read, to correct and keep for the next file. */
import { useState } from "react";
import { TriangleAlertIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useDeleteMapping, useMappings, usePackKinds, useSaveMapping, useSetMapping } from "@/api/hardwareImports";
import type { HardwareImport, HardwareMapping } from "@/api/types";
import { COMPACT } from "@/components/guide-editor/fields";
import { Button } from "@/components/ui/button";
import { DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";
import { ROW_LINE } from "@/components/ui/row-line";
import { failure } from "@/lib/hardware";
import { cn } from "@/lib/utils";

const COMMON = ["kind", "brand", "part_number", "standard", "hole", "notes", "url", "quantity", "cad", "files"];
const UNITS = ["mm", "cm", "m", "in", "ft"] as const;
type Unit = (typeof UNITS)[number];
const GRID =
  "grid grid-cols-1 gap-x-3 gap-y-1 px-3 py-2 @lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_12rem_110px] @lg:items-center";
const LINE = "flex w-full items-center gap-2 @lg:w-auto";
const NARROW = "min-w-0 flex-1 @lg:w-48 @lg:flex-none";

export function Columns({ row, onBack }: { row: HardwareImport; onBack: () => void }) {
  const { t } = useTranslation();
  const kinds = usePackKinds().data ?? [];
  const read = row.columns ?? {};
  const [columns, setColumns] = useState<Record<string, string | null>>(read);
  const [units, setUnits] = useState<Record<string, Unit>>(row.mapping?.units ?? {});
  const [set, setSet] = useState<Record<string, string>>(row.mapping?.set ?? {});
  const [name, setName] = useState("");
  const [chosen, setChosen] = useState("");
  const apply = useSetMapping(row.id);
  const saved = useMappings();
  const save = useSaveMapping();
  const remove = useDeleteMapping();
  const mapping: HardwareMapping = { columns, units, set };
  const fail = (error: unknown) => toast.error(failure(error, t("hardwarePage.saveFailed")));

  const fields = new Map<string, string>();
  for (const kind of kinds) for (const f of kind.fields) fields.set(f.name, f.title ?? f.name);
  const options = [
    ...COMMON.map((c) => [c, t(`hardwareImport.field.${c}`)] as const),
    ["text", t("hardwareImport.words")] as const,
    ...[...fields].filter(([n]) => !COMMON.includes(n)),
  ];
  const kind = kinds.find((k) => k.id === set.kind);
  const pickSet = (key: string, value: string) =>
    setSet((old) => {
      const next = { ...old };
      if (value) next[key] = value;
      else delete next[key];
      // Another kind has other fields.
      return key === "kind" ? (value ? { kind: value } : {}) : next;
    });
  const load = (id: string) => {
    setChosen(id);
    const m = saved.data?.find((x) => String(x.id) === id)?.mapping;
    if (!m) return;
    setColumns({ ...read, ...m.columns });
    setUnits(m.units ?? {});
    setSet(m.set ?? {});
  };

  return (
    <>
    <div className="@container flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto">
      <div role="table" aria-label={t("hardwareImport.columns")} className="shrink-0 rounded-lg border border-border bg-card">
        <div role="row" className={cn(GRID, "hidden border-b border-border text-xs font-medium text-muted-foreground @lg:grid")}>
          <span role="columnheader">{t("hardwareImport.column")}</span>
          <span role="columnheader">{t("hardwareImport.samples")}</span>
          <span role="columnheader">{t("hardwareImport.readAs")}</span>
          <span role="columnheader">{t("hardwareImport.unit")}</span>
        </div>
        {Object.keys(read).map((heading) => {
          const value = columns[heading] ?? "";
          const known = options.some(([v]) => v === value);
          return (
            <div role="row" key={heading} className={cn(GRID, ROW_LINE)}>
              <span role="cell" className="min-w-0 font-medium break-words">
                {heading}
                {!value && (
                  <span className="flex items-center gap-1 text-xs font-normal text-muted-foreground">
                    <TriangleAlertIcon aria-hidden className="size-3" />
                    {t("hardwareImport.notRecognised")}
                  </span>
                )}
              </span>
              <span role="cell" className="min-w-0 truncate text-muted-foreground" title={row.samples?.[heading]?.join(", ")}>
                {row.samples?.[heading]?.join(", ") || "—"}
              </span>
              <span role="cell">
                <select
                  aria-label={t("hardwareImport.readColumn", { name: heading })}
                  className={cn(nativeSelectClass, "w-full")}
                  value={value}
                  onChange={(e) => setColumns((c) => ({ ...c, [heading]: e.target.value || null }))}
                >
                  <option value="">{t("hardwareImport.keep")}</option>
                  {!known && value && <option value={value}>{value}</option>}
                  {options.map(([v, label]) => (
                    <option key={v} value={v}>{label}</option>
                  ))}
                </select>
              </span>
              <span role="cell">
                <select
                  aria-label={t("hardwareImport.unitOf", { name: heading })}
                  className={cn(nativeSelectClass, COMPACT)}
                  value={units[heading] ?? ""}
                  onChange={(e) =>
                    setUnits((u) => {
                      const next = { ...u };
                      if (e.target.value) next[heading] = e.target.value as Unit;
                      else delete next[heading];
                      return next;
                    })
                  }
                >
                  <option value="">{t("hardwareImport.auto")}</option>
                  {UNITS.map((u) => (
                    <option key={u} value={u}>{u}</option>
                  ))}
                </select>
              </span>
            </div>
          );
        })}
      </div>
      <div className="flex flex-col gap-2">
        <p className="text-sm font-medium">{t("hardwareImport.everyRow")}</p>
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          <div className={LINE}>
            <Label htmlFor="set-kind">{t("hardwareImport.kind")}</Label>
            <select id="set-kind" className={cn(nativeSelectClass, NARROW)} value={set.kind ?? ""} onChange={(e) => pickSet("kind", e.target.value)}>
              <option value="">{t("hardwareImport.fromRows")}</option>
              {kinds.map((k) => (
                <option key={k.id} value={k.id}>{k.title}</option>
              ))}
            </select>
          </div>
          {kind?.fields
            .filter((f) => f.options?.length)
            .map((f) => (
              <div key={f.name} className={LINE}>
                <Label htmlFor={`set-${f.name}`}>{f.title ?? f.name}</Label>
                <select id={`set-${f.name}`} className={cn(nativeSelectClass, NARROW)} value={set[f.name] ?? ""} onChange={(e) => pickSet(f.name, e.target.value)}>
                  <option value="">{t("hardwareImport.fromRows")}</option>
                  {f.options!.map((o) => {
                    const v = typeof o === "string" ? o : o.value;
                    return <option key={v} value={v}>{typeof o === "string" ? o : (o.label ?? v)}</option>;
                  })}
                </select>
              </div>
            ))}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className={LINE}>
          <Label htmlFor="mapping-saved">{t("hardwareImport.saved")}</Label>
          <select
            id="mapping-saved"
            className={cn(nativeSelectClass, NARROW)}
            value={chosen}
            disabled={!saved.data?.length}
            title={saved.data?.length ? undefined : t("hardwareImport.noneSaved")}
            onChange={(e) => load(e.target.value)}
          >
            <option value="">{t(saved.data?.length ? "hardwareImport.choose" : "hardwareImport.noneSaved")}</option>
            {saved.data?.map((m) => (
              <option key={m.id} value={m.id}>{m.name}</option>
            ))}
          </select>
          <Button
            type="button"
            variant="outline"
            className={COMPACT}
            disabled={!chosen}
            title={chosen ? undefined : t("hardwareImport.chooseFirst")}
            onClick={() => remove.mutate(Number(chosen), { onSuccess: () => setChosen(""), onError: fail })}
          >
            {t("common.delete")}
          </Button>
        </div>
        <form
          className={LINE}
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim())
              save.mutate({ name: name.trim(), mapping }, { onSuccess: () => toast.success(t("hardwareImport.mappingSaved")), onError: fail });
          }}
        >
          <Label htmlFor="mapping-name">{t("hardwareImport.saveAs")}</Label>
          <Input id="mapping-name" className={NARROW} maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />
          <Button type="submit" variant="outline" className={COMPACT} disabled={!name.trim()} title={name.trim() ? undefined : t("hardwareImport.nameFirst")}>
            {t("common.save")}
          </Button>
        </form>
      </div>
    </div>
      <DialogFooter>
        <Button type="button" variant="outline" className="sm:mr-auto" onClick={onBack}>{t("hardwareImport.back")}</Button>
        <Button type="button" disabled={apply.isPending} onClick={() => apply.mutate(mapping, { onError: fail })}>
          {t("hardwareImport.readAgain")}
        </Button>
      </DialogFooter>
    </>
  );
}
