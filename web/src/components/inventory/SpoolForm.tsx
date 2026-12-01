/**
 * Create/edit dialog for a spool (P5 Task 9). Fully controlled (`open`/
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
import { useEffect, useState, type FormEvent } from "react";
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
import { Button } from "@/components/ui/button";
import { FormDialog } from "@/components/ui/form-dialog";
import {
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ColorField } from "@/components/ui/color-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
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

function fieldsFor(spool: SpoolOut | undefined, prefill: SpoolFormPrefill | undefined) {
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
    lastDried: toLocalInput(spool?.last_dried_at),
  };
}

export function SpoolForm({
  open,
  onOpenChange,
  spool,
  prefill,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  spool?: SpoolOut;
  prefill?: SpoolFormPrefill;
  onSaved?: (spool: SpoolOut) => void;
}) {
  const isEdit = spool !== undefined;
  const { can } = useAuth();
  const canWrite = can("inventory:write");
  const materials = useMaterials();
  const createSpool = useCreateSpool();
  const patchSpool = usePatchSpool();
  const mutation = isEdit ? patchSpool : createSpool;

  const [fields, setFields] = useState(() => fieldsFor(spool, prefill));
  const [grossWeight, setGrossWeight] = useState("");
  const [created, setCreated] = useState<SpoolOut | null>(null);
  const [suppliers, setSuppliers] = useState<SpoolSupplierLink[]>(spool?.suppliers ?? []);
  const { t } = useTranslation();
  const putSuppliers = usePutSpoolSuppliers();
  const snap = (f: unknown, g: string, s: unknown) => JSON.stringify([f, g, s]);
  const [baseline, setBaseline] = useState(() => snap(fieldsFor(spool, prefill), "", spool?.suppliers ?? []));
  const dirty = snap(fields, grossWeight, suppliers) !== baseline;

  useOnOpen(open, () => {
    setBaseline(snap(fieldsFor(spool, prefill), "", spool?.suppliers ?? []));
    setFields(fieldsFor(spool, prefill));
    setGrossWeight("");
    setSuppliers(spool?.suppliers ?? []);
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

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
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

  return (
    <FormDialog open={open} onOpenChange={onOpenChange} dirty={dirty} busy={mutation.isPending || putSuppliers.isPending} className="sm:max-w-xl">
        <form onSubmit={handleSubmit}>
          <DialogHeader>
            <DialogTitle>{isEdit ? t("spoolForm.edit") : t("spoolForm.new")}</DialogTitle>
            <DialogDescription>
              {t("spoolForm.desc")}
            </DialogDescription>
          </DialogHeader>

          <div className="flex max-h-[60vh] flex-col gap-4 overflow-y-auto py-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="spool-material">{t("spoolForm.fromMaterialOpt")}</Label>
              <Select
                aria-label={t("spoolForm.fromMaterial")}
                value={fields.materialId != null ? String(fields.materialId) : "none"}
                onValueChange={handleMaterialChange}
                disabled={!canWrite}
              >
                <SelectTrigger id="spool-material" aria-label={t("spoolForm.fromMaterial")} className="w-full">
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
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="spool-type">{t("spoolForm.type")}</Label>
                <Select
                  aria-label={t("spoolForm.type")}
                  value={fields.materialType}
                  onValueChange={(v) => setFields((f) => ({ ...f, materialType: v }))}
                  disabled={!canWrite}
                >
                  <SelectTrigger id="spool-type" aria-label={t("spoolForm.type")} className="w-full">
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
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="spool-brand">{t("spoolForm.brand")}</Label>
                <Input
                  id="spool-brand"
                  value={fields.brand}
                  onChange={(e) => setFields((f) => ({ ...f, brand: e.target.value }))}
                  disabled={!canWrite}
                />
              </div>
            </div>

            <div className="flex flex-col gap-1.5">
              <Label htmlFor="spool-color">{t("spoolForm.colour")}</Label>
              <div className="flex items-center gap-2">
                <ColorField
                  id="spool-color"
                  label={t("spoolForm.colour")}
                  value={fields.colorHex}
                  onChange={(hex) => setFields((f) => ({ ...f, colorHex: hex }))}
                  catalog
                  onCatalogPick={applyCatalog}
                  disabled={!canWrite}
                  className="w-36 shrink-0"
                />
                <Input
                  aria-label={t("spoolForm.colourName")}
                  placeholder={t("spoolForm.colourName")}
                  value={fields.colorName}
                  onChange={(e) => setFields((f) => ({ ...f, colorName: e.target.value }))}
                  disabled={!canWrite}
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="spool-label-weight">{t("spoolForm.labelWeight")}</Label>
                <Input
                  id="spool-label-weight"
                  type="number"
                  value={fields.labelWeight}
                  onChange={(e) => setFields((f) => ({ ...f, labelWeight: e.target.value }))}
                  disabled={!canWrite}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="spool-empty-weight">{t("spoolForm.emptyWeight")}</Label>
                <Input
                  id="spool-empty-weight"
                  type="number"
                  value={fields.emptyWeight}
                  onChange={(e) => setFields((f) => ({ ...f, emptyWeight: e.target.value }))}
                  disabled={!canWrite}
                />
              </div>
            </div>

            <div className="flex flex-col gap-1.5">
              <Label htmlFor="spool-used-weight">{t("spoolForm.used")}</Label>
              <Input
                id="spool-used-weight"
                type="number"
                value={fields.usedWeight}
                onChange={(e) => setFields((f) => ({ ...f, usedWeight: e.target.value }))}
                disabled={!canWrite}
              />
            </div>

            <div className="flex flex-col gap-1.5 rounded-[6px] border p-2.5">
              <Label htmlFor="spool-gross-weight">{t("spoolForm.weigh")}</Label>
              <div className="flex items-center gap-2">
                <Input
                  id="spool-gross-weight"
                  type="number"
                  value={grossWeight}
                  onChange={(e) => setGrossWeight(e.target.value)}
                  disabled={!canWrite || empty == null}
                  className="w-32"
                  placeholder={empty == null ? t("spoolForm.setEmptyFirst") : t("spoolForm.example")}
                />
                <span className="font-mono text-xs tabular-nums text-muted-foreground">
                  {weighedUsed != null ? t("spoolForm.weighedUsed", { g: weighedUsed.toFixed(1) }) : ""}
                </span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={!canWrite || weighedUsed == null}
                  onClick={applyWeighed}
                >
                  {t("spoolForm.apply")}
                </Button>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="spool-cost">{t("spoolForm.cost")}</Label>
                <Input
                  id="spool-cost"
                  type="number"
                  value={fields.costPerKg}
                  onChange={(e) => setFields((f) => ({ ...f, costPerKg: e.target.value }))}
                  disabled={!canWrite}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="spool-low-stock">{t("spoolForm.lowStock")}</Label>
                <Input
                  id="spool-low-stock"
                  type="number"
                  value={fields.lowStockG}
                  onChange={(e) => setFields((f) => ({ ...f, lowStockG: e.target.value }))}
                  disabled={!canWrite}
                />
              </div>
            </div>

            {isEdit ? (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="spool-last-dried">{t("spoolForm.lastDried")}</Label>
                <Input
                  id="spool-last-dried"
                  type="datetime-local"
                  value={fields.lastDried}
                  onChange={(e) => setFields((f) => ({ ...f, lastDried: e.target.value }))}
                  disabled={!canWrite}
                />
              </div>
            ) : null}

            <div className="flex flex-col gap-1.5">
              <Label htmlFor="spool-location">{t("spoolForm.location")}</Label>
              <LocationCombobox
                initialName={spool?.location}
                onChange={(locationId) => setFields((f) => ({ ...f, locationId }))}
                disabled={!canWrite}
              />
            </div>

            <div className="flex flex-col gap-1.5">
              <Label>{t("spoolAdmin.sup.title")}</Label>
              <SupplierListEditor value={suppliers} onChange={setSuppliers} disabled={!canWrite} />
            </div>

            <div className="flex flex-col gap-1.5">
              <Label htmlFor="spool-tray-uuid">{t("spoolForm.trayUuid")}</Label>
              <Input
                id="spool-tray-uuid"
                value={fields.trayUuid}
                onChange={(e) => setFields((f) => ({ ...f, trayUuid: e.target.value }))}
                disabled={!canWrite || rfidLocked}
                readOnly={rfidLocked}
              />
            </div>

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
          </div>

          {canWrite ? (
            <DialogFooter>
              <Button type="submit" disabled={mutation.isPending}>
                {mutation.isPending ? t("spoolForm.saving") : isEdit ? t("spoolForm.saveChanges") : t("spoolForm.add")}
              </Button>
            </DialogFooter>
          ) : null}
        </form>
    </FormDialog>
  );
}
