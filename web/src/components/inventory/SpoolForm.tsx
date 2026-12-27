/**
 * Create/edit side pane for a spool (P5 Task 9). Fully controlled (`open`/
 * `onOpenChange`) rather than owning its own `DialogTrigger` -- both
 * `SpoolsPage`'s "Add spool" button and `SlotAssignPopover`'s "New spool
 * from this tray" (Task 10) need to open it from elsewhere, the latter
 * with a `prefill` (type/colour/tray_uuid) rather than an existing spool.
 *
 * The "Weigh spool" helper computes `used = label − (gross − empty)` from
 * a gross-weight reading, so the user never has to do that subtraction by
 * hand -- it only activates once `empty_weight_g` is set, since the math
 * is meaningless without it.
 */
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "@/api/client";
import { useMaterials } from "@/api/materials";
import { usePutSpoolSuppliers } from "@/api/spoolAdmin";
import { useCreateSpool, usePatchSpool } from "@/api/spools";
import type { ColorCatalogEntry, MaterialKind, SpoolCreate, SpoolOut, SpoolSupplierLink, SpoolUpdate } from "@/api/types";
import { useOnOpen } from "@/hooks/useOnOpen";
import { LocationCombobox } from "@/components/inventory/LocationCombobox";
import { SupplierListEditor } from "@/components/inventory/SupplierListEditor";
import { useAuth } from "@/api/auth";
import { SpoolKProfilesSection } from "@/components/inventory/SpoolKProfilesSection";
import { FilamentPresetField } from "@/components/inventory/FilamentPresetField";
import { canEditItem, readOnlyText } from "@/lib/permissions";
import { genericPreset } from "@/lib/filamentPresets";
import { Button } from "@/components/ui/button";
import { ColorField } from "@/components/ui/color-field";
import { Input } from "@/components/ui/input";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { SidePane } from "@/components/ui/side-pane";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

const MATERIAL_KINDS: MaterialKind[] = ["PLA", "PETG", "ABS", "ASA", "TPU", "Resin", "Other"];

export interface SpoolFormPrefill {
  material_type?: string;
  color_hex?: string | null;
  tray_uuid?: string | null;
}

/** ISO timestamp -> `datetime-local` value in the viewer's timezone. */
function toLocalInput(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** `copyOf` seeds a new spool from another one: no RFID tag, usage or drying history. */
function fieldsFor(spool: SpoolOut | undefined, prefill: SpoolFormPrefill | undefined, copyOf?: SpoolOut) {
  if (copyOf) {
    return { ...storedFields(copyOf, undefined), trayUuid: "", usedWeight: "0", lastDried: "" };
  }
  return storedFields(spool, prefill);
}

function storedFields(spool: SpoolOut | undefined, prefill: SpoolFormPrefill | undefined) {
  return {
    materialId: spool?.material_id ?? null,
    materialType: spool?.material_type ?? prefill?.material_type ?? "PLA",
    brand: spool?.brand ?? "",
    colorHex: spool?.color_hex ?? prefill?.color_hex ?? "",
    colorName: spool?.color_name ?? "",
    labelWeight: String(spool?.label_weight_g ?? 1000),
    emptyWeight: spool?.empty_weight_g != null ? String(spool.empty_weight_g) : "",
    usedWeight: String(spool?.weight_used_g ?? 0),
    costPerKg: spool?.cost_per_kg != null ? String(spool.cost_per_kg) : "",
    locationId: spool?.location_id ?? null,
    lowStockG: String(spool?.low_stock_g ?? 100),
    trayUuid: spool?.tray_uuid ?? prefill?.tray_uuid ?? "",
    trayInfoIdx: spool?.tray_info_idx ?? "",
    orcaPreset: spool?.orca_preset ?? "",
    nozzleMin: spool?.nozzle_temp_min != null ? String(spool.nozzle_temp_min) : "",
    nozzleMax: spool?.nozzle_temp_max != null ? String(spool.nozzle_temp_max) : "",
    lastDried: toLocalInput(spool?.last_dried_at),
  };
}

type Fields = ReturnType<typeof fieldsFor>;

export function SpoolForm({
  open,
  onOpenChange,
  spool,
  prefill,
  copyOf,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  spool?: SpoolOut;
  prefill?: SpoolFormPrefill;
  /** Create a copy of this spool (someone else's, say). */
  copyOf?: SpoolOut;
  onSaved?: (spool: SpoolOut) => void;
}) {
  const isEdit = spool !== undefined;
  const { can } = useAuth();
  const canWrite = can("inventory:write") && (spool === undefined || canEditItem(spool));
  const source = spool ?? copyOf;
  const materials = useMaterials();
  const createSpool = useCreateSpool();
  const patchSpool = usePatchSpool();
  const mutation = isEdit ? patchSpool : createSpool;

  const [fields, setFields] = useState(() => fieldsFor(spool, prefill, copyOf));
  const [grossWeight, setGrossWeight] = useState("");
  const [created, setCreated] = useState<SpoolOut | null>(null);
  const [suppliers, setSuppliers] = useState<SpoolSupplierLink[]>(source?.suppliers ?? []);
  const { t } = useTranslation();
  const putSuppliers = usePutSpoolSuppliers();
  const snap = (f: unknown, g: string, s: unknown) => JSON.stringify([f, g, s]);
  const [baseline, setBaseline] = useState(() => snap(fieldsFor(spool, prefill, copyOf), "", source?.suppliers ?? []));

  useOnOpen(open, () => {
    setBaseline(snap(fieldsFor(spool, prefill, copyOf), "", source?.suppliers ?? []));
    setFields(fieldsFor(spool, prefill, copyOf));
    setGrossWeight("");
    setSuppliers(source?.suppliers ?? []);
    setCreated(null);
  });
  useEffect(() => {
    if (open) {
      createSpool.reset();
      patchSpool.reset();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const empty = fields.emptyWeight.trim() === "" ? null : Number(fields.emptyWeight);
  const label = Number(fields.labelWeight) || 0;
  const gross = grossWeight.trim() === "" ? null : Number(grossWeight);
  const weighedUsed = empty != null && gross != null ? Math.max(0, label - (gross - empty)) : null;

  function applyWeighed() {
    if (weighedUsed == null) return;
    setFields((f) => ({ ...f, usedWeight: String(Math.round(weighedUsed * 100) / 100) }));
    setGrossWeight("");
  }

  function handleMaterialChange(materialId: string) {
    if (materialId === "none") {
      setFields((f) => ({ ...f, materialId: null }));
      return;
    }
    const material = (materials.data ?? []).find((m) => m.id === Number(materialId));
    setFields((f) => ({
      ...f,
      materialId: Number(materialId),
      materialType: material?.kind ?? f.materialType,
      colorHex: material?.color ?? f.colorHex,
    }));
  }

  function submit() {
    const payload: SpoolCreate = {
      material_id: fields.materialId,
      material_type: fields.materialType,
      brand: fields.brand.trim() || null,
      color_hex: fields.colorHex.trim() || null,
      color_name: fields.colorName.trim() || null,
      label_weight_g: Number(fields.labelWeight) || 0,
      empty_weight_g: fields.emptyWeight.trim() === "" ? null : Number(fields.emptyWeight),
      weight_used_g: Number(fields.usedWeight) || 0,
      cost_per_kg: fields.costPerKg.trim() === "" ? null : Number(fields.costPerKg),
      location_id: fields.locationId,
      low_stock_g: Number(fields.lowStockG) || 0,
      tray_uuid: fields.trayUuid.trim() || null,
      tray_info_idx: fields.trayInfoIdx.trim() || null,
      orca_preset: fields.trayInfoIdx.trim() ? fields.orcaPreset.trim() || null : null,
      nozzle_temp_min: fields.nozzleMin.trim() === "" ? null : Number(fields.nozzleMin),
      nozzle_temp_max: fields.nozzleMax.trim() === "" ? null : Number(fields.nozzleMax),
    };
    // Only a hand-edited stamp is sent: the server then drops the stale temp/hours.
    const dryingEdited = isEdit && fields.lastDried !== toLocalInput(spool.last_dried_at);
    const patch: SpoolUpdate = dryingEdited
      ? { ...payload, last_dried_at: fields.lastDried ? new Date(fields.lastDried).toISOString() : null }
      : payload;
    const finish = async (saved: SpoolOut) => {
      const before = JSON.stringify(spool?.suppliers ?? []);
      if (JSON.stringify(suppliers) !== before) {
        try {
          await putSuppliers.mutateAsync({ id: saved.id, links: suppliers });
        } catch {
          return; // putSuppliers.isError renders below; keep the dialog open
        }
      }
      setCreated(null);
      onSaved?.(saved);
      onOpenChange(false);
    };
    if (isEdit) {
      patchSpool.mutate({ id: spool.id, payload: patch }, { onSuccess: finish });
    } else if (created) {
      // The spool exists already (a previous attempt created it but the
      // supplier PUT failed): never create twice; PATCH any edits made since
      // onto it, then retry the follow-up.
      patchSpool.mutate({ id: created.id, payload }, { onSuccess: finish });
    } else {
      createSpool.mutate(payload, {
        onSuccess: (saved) => {
          setCreated(saved);
          return finish(saved);
        },
      });
    }
  }

  function applyCatalog(entry: ColorCatalogEntry) {
    setFields((f) => ({
      ...f,
      colorHex: entry.hex,
      colorName: entry.color_name,
      brand: f.brand.trim() ? f.brand : entry.manufacturer,
    }));
  }

  const rfidLocked = Boolean(spool?.tray_uuid) && isEdit;
  const base = useMemo(() => JSON.parse(baseline)[0] as Fields, [baseline]);
  const baseSuppliers = useMemo(() => JSON.parse(baseline)[2] as SpoolSupplierLink[], [baseline]);
  const resetLabel = t("editorPage.reset");
  const dash = (v: string) => v || "-";
  /** Changed / was / reset props for a row (saved spools only). */
  function track<K extends keyof Fields>(key: K, fmt: (v: Fields[K]) => ReactNode = (v) => dash(String(v ?? ""))) {
    return {
      changed: isEdit && JSON.stringify(fields[key]) !== JSON.stringify(base[key]),
      was: fmt(base[key]),
      resetLabel,
      onReset: () => setFields((f) => ({ ...f, [key]: base[key] })),
    };
  }
  const dirtyCount =
    (Object.keys(fields) as (keyof Fields)[]).filter((k) => JSON.stringify(fields[k]) !== JSON.stringify(base[k])).length +
    (grossWeight !== "" ? 1 : 0) +
    (JSON.stringify(suppliers) !== JSON.stringify(baseSuppliers) ? 1 : 0);

  return (
    <SidePane
      open={open}
      onOpenChange={onOpenChange}
      title={!isEdit ? t("spoolForm.new") : canWrite ? t("spoolForm.edit") : t("spoolsPage.spool")}
      description={
        canWrite ? (
          t("spoolForm.desc")
        ) : (
          readOnlyText(t, spool?.created_by_username)
        )
      }
      dirtyCount={canWrite ? dirtyCount : 0}
      alwaysSave={canWrite && !isEdit}
      saving={mutation.isPending || putSuppliers.isPending}
      onSave={canWrite ? () => submit() : undefined}
      onDiscard={() => {
        if (!isEdit) return onOpenChange(false);
        setFields(base);
        setGrossWeight("");
        setSuppliers(baseSuppliers);
      }}
      saveLabel={mutation.isPending ? t("spoolForm.saving") : isEdit ? t("spoolForm.saveChanges") : t("spoolForm.add")}
    >
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (canWrite) submit();
        }}
      >
        <SettingsCard title={t("spoolForm.cardFilament")}>
          <SettingsRow
            label={t("spoolForm.fromMaterialOpt")}
            width="full"
            controlId="spool-material"
            {...track("materialId", (v) => (v == null ? t("spoolForm.none") : ((materials.data ?? []).find((m) => m.id === v)?.name ?? `#${v}`)))}
          >
            {(id) => (
              <Select
                aria-label={t("spoolForm.fromMaterial")}
                value={fields.materialId != null ? String(fields.materialId) : "none"}
                onValueChange={handleMaterialChange}
                disabled={!canWrite}
              >
                <SelectTrigger id={id} aria-label={t("spoolForm.fromMaterial")} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">{t("spoolForm.none")}</SelectItem>
                  {(materials.data ?? []).map((m) => (
                    <SelectItem key={m.id} value={String(m.id)}>
                      {m.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </SettingsRow>
          <SettingsRow label={t("spoolForm.type")} controlId="spool-type" {...track("materialType")}>
            {(id) => (
              <Select
                aria-label={t("spoolForm.type")}
                value={fields.materialType}
                onValueChange={(v) => setFields((f) => ({ ...f, materialType: v }))}
                disabled={!canWrite}
              >
                <SelectTrigger id={id} aria-label={t("spoolForm.type")} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {MATERIAL_KINDS.map((kind) => (
                    <SelectItem key={kind} value={kind}>
                      {kind}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </SettingsRow>
          <SettingsRow label={t("spoolForm.brand")} width="full" controlId="spool-brand" {...track("brand")}>
            {(id) => <Input id={id} value={fields.brand} onChange={(e) => setFields((f) => ({ ...f, brand: e.target.value }))} disabled={!canWrite} />}
          </SettingsRow>
          <SettingsRow label={t("spoolForm.colour")} controlId="spool-color" {...track("colorHex")}>
            {(id) => (
              <ColorField
                id={id}
                label={t("spoolForm.colour")}
                value={fields.colorHex}
                onChange={(hex) => setFields((f) => ({ ...f, colorHex: hex }))}
                catalog
                onCatalogPick={applyCatalog}
                disabled={!canWrite}
                className="w-full"
              />
            )}
          </SettingsRow>
          <SettingsRow label={t("spoolForm.colourName")} width="full" {...track("colorName")}>
            {(id) => (
              <Input
                id={id}
                aria-label={t("spoolForm.colourName")}
                value={fields.colorName}
                onChange={(e) => setFields((f) => ({ ...f, colorName: e.target.value }))}
                disabled={!canWrite}
              />
            )}
          </SettingsRow>
        </SettingsCard>

        <SettingsCard title={t("spoolForm.cardWeight")}>
          <SettingsRow label={t("spoolForm.labelWeight")} controlId="spool-label-weight" {...track("labelWeight")}>
            {(id) => (
              <Input id={id} type="number" value={fields.labelWeight} onChange={(e) => setFields((f) => ({ ...f, labelWeight: e.target.value }))} disabled={!canWrite} />
            )}
          </SettingsRow>
          <SettingsRow label={t("spoolForm.emptyWeight")} controlId="spool-empty-weight" {...track("emptyWeight")}>
            {(id) => (
              <Input id={id} type="number" value={fields.emptyWeight} onChange={(e) => setFields((f) => ({ ...f, emptyWeight: e.target.value }))} disabled={!canWrite} />
            )}
          </SettingsRow>
          <SettingsRow label={t("spoolForm.used")} controlId="spool-used-weight" {...track("usedWeight")}>
            {(id) => (
              <Input id={id} type="number" value={fields.usedWeight} onChange={(e) => setFields((f) => ({ ...f, usedWeight: e.target.value }))} disabled={!canWrite} />
            )}
          </SettingsRow>
          {canWrite ? (
            <>
              <SettingsRow label={t("spoolForm.weigh")} controlId="spool-gross-weight">
                {(id) => (
                  <Input
                    id={id}
                    type="number"
                    value={grossWeight}
                    onChange={(e) => setGrossWeight(e.target.value)}
                    disabled={!canWrite || empty == null}
                    placeholder={empty == null ? t("spoolForm.setEmptyFirst") : t("spoolForm.example")}
                  />
                )}
              </SettingsRow>
              <div className="col-span-2 flex items-center justify-between gap-2 border-b border-border/50 py-1.5">
                <span className="min-w-0 truncate font-mono text-xs tabular-nums text-muted-foreground">
                  {weighedUsed != null ? t("spoolForm.weighedUsed", { g: weighedUsed.toFixed(1) }) : ""}
                </span>
                <Button type="button" size="sm" variant="outline" disabled={!canWrite || weighedUsed == null} onClick={applyWeighed}>
                  {t("spoolForm.apply")}
                </Button>
              </div>
            </>
          ) : null}
          <SettingsRow label={t("spoolForm.cost")} controlId="spool-cost" {...track("costPerKg")}>
            {(id) => (
              <Input id={id} type="number" value={fields.costPerKg} onChange={(e) => setFields((f) => ({ ...f, costPerKg: e.target.value }))} disabled={!canWrite} />
            )}
          </SettingsRow>
          <SettingsRow label={t("spoolForm.lowStock")} controlId="spool-low-stock" {...track("lowStockG")}>
            {(id) => (
              <Input id={id} type="number" value={fields.lowStockG} onChange={(e) => setFields((f) => ({ ...f, lowStockG: e.target.value }))} disabled={!canWrite} />
            )}
          </SettingsRow>
        </SettingsCard>

        <SettingsCard title={t("spoolForm.cardStorage")}>
          <SettingsRow label={t("spoolForm.location")} width="full" controlId="spool-location">
            <LocationCombobox
              initialName={source?.location}
              onChange={(locationId) => setFields((f) => ({ ...f, locationId }))}
              disabled={!canWrite}
            />
          </SettingsRow>
          {isEdit ? (
            <SettingsRow label={t("spoolForm.lastDried")} width="full" controlId="spool-last-dried" {...track("lastDried")}>
              {(id) => (
                <Input id={id} type="datetime-local" value={fields.lastDried} onChange={(e) => setFields((f) => ({ ...f, lastDried: e.target.value }))} disabled={!canWrite} />
              )}
            </SettingsRow>
          ) : null}
          <SettingsRow label={t("spoolForm.trayUuid")} width="full" controlId="spool-tray-uuid" {...track("trayUuid")}>
            {(id) => (
              <Input
                id={id}
                value={fields.trayUuid}
                onChange={(e) => setFields((f) => ({ ...f, trayUuid: e.target.value }))}
                disabled={!canWrite || rfidLocked}
                readOnly={rfidLocked}
              />
            )}
          </SettingsRow>
          <SettingsRow label={t("spoolForm.preset")} width="full" controlId="spool-preset" {...track("trayInfoIdx")}>
            {(id) => (
              <FilamentPresetField id={id} value={fields.trayInfoIdx} preset={fields.orcaPreset} onChange={(v, preset) => setFields((f) => ({ ...f, trayInfoIdx: v, orcaPreset: preset ?? "" }))} disabled={!canWrite} />
            )}
          </SettingsRow>
          <SettingsRow label={t("spoolForm.nozzleTemp")} width="full" controlId="spool-nozzle-min" {...track("nozzleMin")}>
            {(id) => (
              <div className="flex items-center gap-2">
                <Input id={id} type="number" min={0} value={fields.nozzleMin} placeholder={String(genericPreset(fields.materialType)?.min ?? "")} onChange={(e) => setFields((f) => ({ ...f, nozzleMin: e.target.value }))} disabled={!canWrite} />
                <span>-</span>
                <Input aria-label={t("spoolForm.nozzleMax")} type="number" min={0} value={fields.nozzleMax} placeholder={String(genericPreset(fields.materialType)?.max ?? "")} onChange={(e) => setFields((f) => ({ ...f, nozzleMax: e.target.value }))} disabled={!canWrite} />
              </div>
            )}
          </SettingsRow>
          <div className="col-span-2 flex flex-col gap-1.5 py-2">
            <span className="text-[13px]">{t("spoolAdmin.sup.title")}</span>
            <SupplierListEditor value={suppliers} onChange={setSuppliers} disabled={!canWrite} />
          </div>
        </SettingsCard>

        {spool ? <SpoolKProfilesSection spoolId={spool.id} canWrite={canWrite} /> : null}

        {putSuppliers.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {putSuppliers.error instanceof ApiError ? putSuppliers.error.detail : t("spoolAdmin.sup.saveFailed")}
          </p>
        ) : null}
        {mutation.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {mutation.error instanceof ApiError ? mutation.error.detail : t("spoolForm.saveFailed")}
          </p>
        ) : null}
      </form>
    </SidePane>
  );
}
