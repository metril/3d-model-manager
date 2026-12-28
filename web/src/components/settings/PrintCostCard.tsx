/**
 * Print cost estimate rates card (R11-B item 14): the General tab's editor
 * for `filament_cost_per_kg`/`machine_cost_per_hour` in the DB-backed
 * `AppSettings` (`GET`/`PUT /settings/app`) -- the two rates the server
 * (`app.services.costing`) prices every run and plate estimate with.
 * Currency-agnostic (no `currency_symbol` setting
 * yet -- out of scope), so labels just say "per kg"/"per hour". Mirrors
 * `AutomationCard`'s draft/save/alert/"Saved." card conventions, spreading
 * the OTHER four `AppSettings` fields through unchanged on every `PUT`
 * (full replace, not a per-field patch).
 */
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { useState } from "react";

import { toast } from "sonner";

import { useRepriceRuns } from "@/api/archives";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import type { HaEntity } from "@/api/types";
import { EntityCombobox } from "@/components/ui/entity-combobox";
import { useAppSettings, useUpdateAppSettings } from "@/api/appSettings";
import { ApiError } from "@/api/client";
import type { AppSettings } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { useSettingsFormEntry } from "@/components/settings/useSettingsForm";
import { Skeleton } from "@/components/ui/skeleton";
import { nativeSelectClass } from "@/components/ui/native-select";

interface Draft {
  filament_cost_per_kg: string;
  machine_cost_per_hour: string;
  energy_cost_per_kwh: string;
}

type DraftErrors = Partial<Record<keyof Draft | "currency", string>>;

function seedDraft(settings: AppSettings): Draft {
  return {
    filament_cost_per_kg: String(settings.filament_cost_per_kg),
    machine_cost_per_hour: String(settings.machine_cost_per_hour),
    energy_cost_per_kwh: String(settings.energy_cost_per_kwh),
  };
}

function validateField(raw: string, t: TFunction): string | undefined {
  const trimmed = raw.trim();
  if (trimmed === "") return t("settingsPrintCost.required");
  const n = Number(trimmed);
  if (Number.isNaN(n)) return t("settingsPrintCost.mustBeNumber");
  if (n < 0) return t("settingsPrintCost.mustBePositive");
  return undefined;
}

/** Monetary sensors, or anything priced per kWh. */
const isPriceSensor = (e: HaEntity) =>
  e.device_class === "monetary" || (e.unit ?? "").toLowerCase().includes("/kwh");

export function PrintCostCard() {
  const { t } = useTranslation();
  const settings = useAppSettings();
  const update = useUpdateAppSettings();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [errors, setErrors] = useState<DraftErrors>({});
  const [priceSource, setPriceSource] = useState<"fixed" | "homeassistant" | null>(null);
  const [priceEntity, setPriceEntity] = useState<string | null>(null);
  const [currency, setCurrencyDraft] = useState<string | null>(null);
  const reprice = useRepriceRuns();
  const [repriceCount, setRepriceCount] = useState<number | null>(null);

  if (settings.data && draft === null) {
    setDraft(seedDraft(settings.data));
    setPriceSource(settings.data.energy_price_source);
    setPriceEntity(settings.data.energy_price_ha_entity);
    setCurrencyDraft(settings.data.currency ?? "");
  }

  const dirtyCount =
    settings.data && draft
      ? (Object.keys(draft) as (keyof Draft)[]).filter((k) => draft[k] !== seedDraft(settings.data!)[k]).length +
        Number((currency ?? "") !== (settings.data.currency ?? "")) +
        Number((priceSource ?? "fixed") !== settings.data.energy_price_source) +
        Number((priceEntity ?? "") !== (settings.data.energy_price_ha_entity ?? ""))
      : 0;
  const { managed } = useSettingsFormEntry("print-cost", {
    count: dirtyCount,
    save,
    discard: () => {
      if (!settings.data) return;
      setDraft(seedDraft(settings.data));
      setPriceSource(settings.data.energy_price_source);
      setPriceEntity(settings.data.energy_price_ha_entity);
      setCurrencyDraft(settings.data.currency ?? "");
      setErrors({});
    },
  });

  if (settings.isLoading || draft === null) return <Skeleton className="h-56 w-full rounded-xl" />;

  if (settings.isError || !settings.data) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>{t("settingsPrintCost.title")}</CardTitle>
          <CardDescription>
            {settings.error instanceof ApiError ? settings.error.detail : t("settingsPrintCost.loadError")}
          </CardDescription>
        </CardHeader>
      </Card>
    );
  }

  function setField(key: keyof Draft, value: string) {
    setDraft((prev) => (prev ? { ...prev, [key]: value } : prev));
    setErrors((prev) => (prev[key] ? { ...prev, [key]: undefined } : prev));
  }

  function validate(current: Draft): boolean {
    const next: DraftErrors = {};
    (Object.keys(current) as (keyof Draft)[]).forEach((key) => {
      const message = validateField(current[key], t);
      if (message) next[key] = message;
    });
    setErrors(next);
    return Object.keys(next).length === 0;
  }

  function save(): Promise<unknown> | undefined {
    if (!settings.data || !draft) return undefined;
    if (!validate(draft)) return undefined;
    const code = (currency ?? "").trim().toUpperCase();
    if (code !== "" && !/^[A-Z]{3}$/.test(code)) {
      setErrors((prev) => ({ ...prev, currency: t("settingsPrintCost.currencyInvalid") }));
      return undefined;
    }
    return update.mutateAsync({
      filament_cost_per_kg: Number(draft.filament_cost_per_kg),
      machine_cost_per_hour: Number(draft.machine_cost_per_hour),
      energy_cost_per_kwh: Number(draft.energy_cost_per_kwh),
      energy_price_source: priceSource ?? "fixed",
      energy_price_ha_entity: (priceEntity ?? "").trim(),
      currency: code,
    });
  }

  const base = settings.data;
  const baseDraft = seedDraft(base);
  const baseCurrency = base.currency ?? "";
  const changed = {
    filament_cost_per_kg: draft.filament_cost_per_kg !== baseDraft.filament_cost_per_kg,
    machine_cost_per_hour: draft.machine_cost_per_hour !== baseDraft.machine_cost_per_hour,
    energy_cost_per_kwh: draft.energy_cost_per_kwh !== baseDraft.energy_cost_per_kwh,
    currency: (currency ?? "") !== baseCurrency,
    source: (priceSource ?? "fixed") !== base.energy_price_source,
    entity: (priceEntity ?? "") !== (base.energy_price_ha_entity ?? ""),
  };
  const resetLabel = t("editorPage.reset");
  const rowProps = (key: keyof Draft, reset: () => void) => ({
    changed: changed[key],
    was: baseDraft[key],
    resetLabel,
    onReset: reset,
  });

  return (
    <SettingsCard title={t("settingsPrintCost.title")} description={t("settingsPrintCost.description")}>
      <SettingsRow label={t("settingsPrintCost.filament")} controlId="filament-cost" {...rowProps("filament_cost_per_kg", () => setField("filament_cost_per_kg", baseDraft.filament_cost_per_kg))}>
        {(id) => (
          <Input
            id={id}
            type="number"
            min={0}
            step="any"
            value={draft.filament_cost_per_kg}
            onChange={(e) => setField("filament_cost_per_kg", e.target.value)}
            aria-invalid={Boolean(errors.filament_cost_per_kg)}
          />
        )}
      </SettingsRow>
      {errors.filament_cost_per_kg ? (
        <p role="alert" className="col-span-2 pb-1.5 text-xs text-destructive">
          {errors.filament_cost_per_kg}
        </p>
      ) : null}
      <SettingsRow
        label={t("settingsPrintCost.machine")}
        controlId="machine-cost"
        hint={errors.machine_cost_per_hour ? undefined : t("settingsPrintCost.machineHint")}
        {...rowProps("machine_cost_per_hour", () => setField("machine_cost_per_hour", baseDraft.machine_cost_per_hour))}
      >
        {(id) => (
          <Input
            id={id}
            type="number"
            min={0}
            step="any"
            value={draft.machine_cost_per_hour}
            onChange={(e) => setField("machine_cost_per_hour", e.target.value)}
            aria-invalid={Boolean(errors.machine_cost_per_hour)}
          />
        )}
      </SettingsRow>
      {errors.machine_cost_per_hour ? (
        <p role="alert" className="col-span-2 pb-1.5 text-xs text-destructive">
          {errors.machine_cost_per_hour}
        </p>
      ) : null}
      <SettingsRow
        label={t("settingsPrintCost.energy")}
        controlId="energy-cost"
        hint={errors.energy_cost_per_kwh ? undefined : priceSource === "homeassistant" ? t("settingsPrintCost.energyFallback") : t("settingsPrintCost.energyZero")}
        {...rowProps("energy_cost_per_kwh", () => setField("energy_cost_per_kwh", baseDraft.energy_cost_per_kwh))}
      >
        {(id) => (
          <Input
            id={id}
            type="number"
            min={0}
            step="any"
            value={draft.energy_cost_per_kwh}
            onChange={(e) => setField("energy_cost_per_kwh", e.target.value)}
            aria-invalid={Boolean(errors.energy_cost_per_kwh)}
          />
        )}
      </SettingsRow>
      {errors.energy_cost_per_kwh ? (
        <p role="alert" className="col-span-2 pb-1.5 text-xs text-destructive">
          {errors.energy_cost_per_kwh}
        </p>
      ) : null}
      <SettingsRow
        label={t("settingsPrintCost.currency")}
        controlId="currency-code"
        hint={errors.currency ? undefined : t("settingsPrintCost.currencyHint")}
        changed={changed.currency}
        was={baseCurrency || "-"}
        resetLabel={resetLabel}
        onReset={() => setCurrencyDraft(baseCurrency)}
      >
        {(id) => (
          <Input
            id={id}
            maxLength={3}
            placeholder="USD"
            value={currency ?? ""}
            onChange={(e) => {
              setCurrencyDraft(e.target.value);
              setErrors((prev) => (prev.currency ? { ...prev, currency: undefined } : prev));
            }}
            aria-invalid={Boolean(errors.currency)}
          />
        )}
      </SettingsRow>
      {errors.currency ? (
        <p role="alert" className="col-span-2 pb-1.5 text-xs text-destructive">
          {errors.currency}
        </p>
      ) : null}
      <SettingsRow
        label={t("settingsPrintCost.priceSource")}
        controlId="energy-price-source"
        width="full"
        changed={changed.source}
        was={base.energy_price_source === "homeassistant" ? t("settingsPrintCost.haSensor") : t("settingsPrintCost.fixed")}
        resetLabel={resetLabel}
        onReset={() => setPriceSource(base.energy_price_source)}
      >
        {(id) => (
          <select
            id={id}
            className={`${nativeSelectClass} w-full`}
            value={priceSource ?? "fixed"}
            onChange={(e) => setPriceSource(e.target.value as "fixed" | "homeassistant")}
          >
            <option value="fixed">{t("settingsPrintCost.fixed")}</option>
            <option value="homeassistant">{t("settingsPrintCost.haSensor")}</option>
          </select>
        )}
      </SettingsRow>
      {priceSource === "homeassistant" ? (
        <>
          <SettingsRow
            label={t("settingsPrintCost.entity")}
            controlId="energy-price-entity"
            width="full"
            changed={changed.entity}
            was={base.energy_price_ha_entity || "-"}
            resetLabel={resetLabel}
            onReset={() => setPriceEntity(base.energy_price_ha_entity)}
          >
            {(id) => (
              <EntityCombobox
                id={id}
                ariaLabel={t("settingsPrintCost.entity")}
                domain={["sensor"]}
                filter={isPriceSensor}
                placeholder="sensor.electricity_price"
                value={priceEntity ?? ""}
                onChange={setPriceEntity}
              />
            )}
          </SettingsRow>
          <p className="col-span-2 pb-1.5 text-xs text-muted-foreground">{t("settingsPrintCost.entitiesHint")}</p>
        </>
      ) : null}

      {!managed ? (
        <div className="col-span-2 flex items-center gap-3 py-2">
          <Button type="button" disabled={update.isPending} onClick={() => void save()}>
            {update.isPending ? t("settingsPrintCost.saving") : t("common.save")}
          </Button>
          {update.isSuccess && <p className="text-sm text-success">{t("settingsPrintCost.saved")}</p>}
        </div>
      ) : null}
      {/* No line of its own right under a row, which has one. */}
      <div className="col-span-2 flex flex-wrap items-center gap-3 border-t py-3 [[data-slot=settings-row]+&]:border-t-0">
        <Button
          type="button"
          variant="outline"
          disabled={reprice.isPending}
          onClick={() =>
            reprice.mutate(true, {
              onSuccess: (res) =>
                res.repriced === 0
                  ? toast(t("settingsPrintCost.noneToReprice"))
                  : setRepriceCount(res.repriced),
              onError: () => toast.error(t("settingsPrintCost.checkError")),
            })
          }
        >
          {t("settingsPrintCost.reprice")}
        </Button>
        <p className="text-xs text-muted-foreground">{t("settingsPrintCost.repriceHint")}</p>
      </div>
      <ConfirmDialog
        open={repriceCount !== null}
        onOpenChange={(o) => !o && setRepriceCount(null)}
        title={t("settingsPrintCost.repriceTitle", { count: repriceCount ?? 0 })}
        description={t("settingsPrintCost.repriceDesc")}
        confirmLabel={t("settingsPrintCost.repriceConfirm", { n: repriceCount ?? 0 })}
        onConfirm={() =>
          reprice.mutate(false, {
            onSuccess: (res) =>
              toast.success(
                t("settingsPrintCost.repriced", {
                  count: res.repriced,
                  delta: `${res.delta >= 0 ? "+" : ""}${res.delta.toFixed(2)}`,
                }),
              ),
            onError: () => toast.error(t("settingsPrintCost.repriceFailed")),
          })
        }
      />
      {update.isError && (
        <p role="alert" className="col-span-2 pb-2 text-sm text-destructive">
          {update.error instanceof ApiError ? update.error.detail : t("settingsPrintCost.saveError")}
        </p>
      )}
    </SettingsCard>
  );
}
