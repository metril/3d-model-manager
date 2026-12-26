/**
 * Printer setup wizard on Settings (M4 Task 8): gated on the
 * `printer_enabled` feature flag (`GET /features`); when on, lists
 * configured printers with an edit form each (Test connection, Save,
 * confirm-gated Delete) plus an "Add a printer" form. Mirrors
 * `StorageSettingsCard`'s draft-state + pending-disable + `role="alert"`
 * error conventions, and its masked-secret UX for `access_code`:
 * `PrinterOut` never carries the code (only `access_code_set`), so the
 * input always starts blank -- typing a value sends it, leaving it blank
 * means "keep the stored one" (PATCH only).
 *
 * Round 8 T1 hardening: the serial is now REQUIRED (server-side too --
 * `PrinterCreate`/`PrinterUpdate` reject a blank/null serial), and every
 * other create field is checked client-side before the request ever goes
 * out -- a "Detect" button beside the Serial input reads the serial
 * straight off the printer's TLS cert (`POST /printers/detect-serial`) so
 * the user doesn't have to hunt for it on the printer's screen.
 */
import { useTranslation } from "react-i18next";
import { useState } from "react";
import { PlusIcon, Trash2Icon } from "lucide-react";

import { PlugConfig } from "@/components/settings/PlugConfig";
import { ApiError } from "@/api/client";
import { useFeatures } from "@/api/features";
import { useDiagnostic, useDiscover } from "@/api/printerOps";
import {
  useCreatePrinter,
  useDeletePrinter,
  useDetectSerial,
  usePrinters,
  useTestPrinter,
  useUpdatePrinter,
} from "@/api/printers";
import type { DiagnosticCheck, DiscoveredPrinter, PrinterOut, PrinterUpdate } from "@/api/types";
import { useAuth } from "@/api/auth";
import { MqttDebugModal } from "@/components/printer/MqttDebugModal";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { DiagnosticChecks, DiagnosticModal } from "@/components/print/modals";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { PrinterDetectionSection } from "@/components/settings/PrinterDetectionSection";
import { PrinterCameraSection } from "@/components/settings/PrinterCameraSection";
import { PrinterPlateCheckSection } from "@/components/settings/PrinterPlateCheckSection";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { cn } from "@/lib/utils";
import { Skeleton } from "@/components/ui/skeleton";
import { PRINTER_MODELS } from "@/lib/printerState";
import { nativeSelectClass } from "@/components/ui/native-select";

interface PrinterDraft {
  name: string;
  host: string;
  serial: string;
  model: string;
  access_code: string;
  buildVolumeX: string;
  buildVolumeY: string;
  buildVolumeZ: string;
  wearCost: string;
}

// `buildVolume` isn't a `PrinterDraft` key -- the partial-fill validation
// error applies to all three build-volume fields together, not any one.
type DraftErrors = Partial<Record<keyof PrinterDraft, string>> & { buildVolume?: string };

function emptyDraft(): PrinterDraft {
  // Blank build-volume fields mean "don't send `build_volume_mm`" on
  // create -- the server seeds it from a model->volume map instead.
  return {
    name: "",
    host: "",
    serial: "",
    model: "",
    access_code: "",
    buildVolumeX: "",
    buildVolumeY: "",
    buildVolumeZ: "",
    wearCost: "",
  };
}

/** A saved printer's `access_code` is never returned by the API (only
 * `access_code_set`) -- the field always seeds blank, which is what "leave
 * unchanged" looks like on save (mirrors `StorageBackendForm.seedDraft`). */
function seedDraft(printer: PrinterOut): PrinterDraft {
  return {
    name: printer.name,
    host: printer.host,
    serial: printer.serial,
    model: printer.model ?? "",
    access_code: "",
    buildVolumeX: printer.build_volume_mm?.x != null ? String(printer.build_volume_mm.x) : "",
    buildVolumeY: printer.build_volume_mm?.y != null ? String(printer.build_volume_mm.y) : "",
    buildVolumeZ: printer.build_volume_mm?.z != null ? String(printer.build_volume_mm.z) : "",
    wearCost: printer.wear_cost_per_hour != null ? String(printer.wear_cost_per_hour) : "",
  };
}

export function PrinterSetupCard() {
  const { t } = useTranslation();
  const features = useFeatures();
  // Also shown on the dashboard, where not everyone may add a printer.
  const canSettings = useAuth().can("settings:write");

  if (!canSettings) return null;
  if (features.isLoading) return <Skeleton className="h-48 w-full rounded-xl" />;

  if (!features.data?.printer_enabled) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>{t("settingsPrinterSetup.title")}</CardTitle>
          <CardDescription>{t("settingsPrinterSetup.off")}</CardDescription>
        </CardHeader>
      </Card>
    );
  }

  return <EnabledPrinterSetupCard />;
}

type Fill = { seq: number; values: Partial<PrinterDraft> };

/** Default scan target: the /24 of the first saved printer, else blank (server picks). */
function defaultCidr(printers: PrinterOut[]): string {
  const m = printers[0]?.host.match(/^(\d+\.\d+\.\d+)\.\d+$/);
  return m ? `${m[1]}.0/24` : "";
}

function DiscoverSection({
  defaultValue,
  onPick,
}: {
  defaultValue: string;
  onPick: (d: DiscoveredPrinter) => void;
}) {
  const { t } = useTranslation();
  const [cidr, setCidr] = useState<string | null>(null);
  const discover = useDiscover();
  const value = cidr ?? defaultValue;
  return (
    <div className="space-y-2 rounded-lg border border-dashed border-border p-3">
      <h2 className="text-sm font-semibold text-foreground">{t("settingsPrinterSetup.discover")}</h2>
      <div className="flex gap-1.5">
        <Input
          aria-label={t("settingsPrinterSetup.subnet")}
          value={value}
          placeholder={t("settingsPrinterSetup.subnetPlaceholder")}
          onChange={(e) => setCidr(e.target.value)}
        />
        <Button
          type="button"
          variant="outline"
          disabled={discover.isPending}
          onClick={() => discover.mutate(value.trim() || null)}
        >
          {discover.isPending ? t("settingsPrinterSetup.scanning") : t("settingsPrinterSetup.scan")}
        </Button>
      </div>
      {discover.isError ? (
        <p role="alert" className="text-xs text-destructive">
          {discover.error instanceof ApiError ? discover.error.detail : t("settingsPrinterSetup.scanFailed")}
        </p>
      ) : null}
      {discover.data && discover.data.length === 0 ? (
        <p className="text-xs text-muted-foreground">{t("settingsPrinterSetup.noneFound")}</p>
      ) : null}
      <ul className="space-y-1">
        {(discover.data ?? []).map((d) => (
          <li key={`${d.host}-${d.serial}`}>
            <button
              type="button"
              className="w-full rounded-md border px-2 py-1 text-left text-sm hover:bg-muted"
              onClick={() => onPick(d)}
            >
              {d.model_hint ?? t("settingsPrinterSetup.bambuPrinter")} · {d.host} · {d.serial}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function EnabledPrinterSetupCard() {
  const { t } = useTranslation();
  const printers = usePrinters();
  const [fill, setFill] = useState<Fill | null>(null);
  // `null` = nothing picked yet: follow the first saved printer, else the add form.
  const [picked, setPicked] = useState<number | "new" | null>(null);
  const list = printers.data ?? [];
  const selected: number | "new" =
    picked === "new" || (picked != null && list.some((p) => p.id === picked)) ? picked : (list[0]?.id ?? "new");
  const current = typeof selected === "number" ? list.find((p) => p.id === selected) : undefined;

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("settingsPrinterSetup.title")}</CardTitle>
        <CardDescription>{t("settingsPrinterSetup.description")}</CardDescription>
      </CardHeader>
      <CardContent className="@container">
        {printers.isLoading ? (
          <Skeleton className="h-24 w-full rounded-lg" />
        ) : printers.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {printers.error instanceof ApiError ? printers.error.detail : t("settingsPrinterSetup.loadError")}
          </p>
        ) : (
          <div className="flex flex-col gap-4 @min-[43rem]:flex-row">
            <nav aria-label={t("settingsPrinterSetup.title")} className="flex shrink-0 flex-col gap-1 @min-[43rem]:w-52">
              {list.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  aria-current={selected === p.id ? "true" : undefined}
                  onClick={() => setPicked(p.id)}
                  className={cn(
                    "truncate rounded-md px-3 py-2 text-left text-sm hover:bg-muted",
                    selected === p.id && "bg-muted font-medium text-primary",
                  )}
                >
                  {p.name}
                </button>
              ))}
              <button
                type="button"
                aria-current={selected === "new" ? "true" : undefined}
                onClick={() => setPicked("new")}
                className={cn(
                  "flex items-center gap-1.5 truncate rounded-md px-3 py-2 text-left text-sm hover:bg-muted",
                  selected === "new" && "bg-muted font-medium text-primary",
                )}
              >
                <PlusIcon className="size-3.5" />
                {t("settingsPrinterSetup.addPrinter")}
              </button>
            </nav>
            <div className="min-w-0 flex-1 space-y-4">
              {current ? (
                <PrinterEditor key={current.id} printer={current} />
              ) : (
                <>
                  <DiscoverSection
                    defaultValue={defaultCidr(list)}
                    onPick={(d) =>
                      setFill((f) => ({
                        seq: (f?.seq ?? 0) + 1,
                        values: { name: d.model_hint ?? t("settingsPrinterSetup.bambuPrinter"), host: d.host, serial: d.serial, model: d.model_hint ?? "" },
                      }))
                    }
                  />
                  <PrinterEditor fill={fill} />
                </>
              )}
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

/** A card too narrow for label beside control stacks them instead of
 * squeezing the input. */
const STACK_NARROW =
  "@container [&>div]:@max-[25rem]:grid-cols-1 [&>div>*]:@max-[25rem]:col-span-1";

function PrinterEditor({ printer, fill }: { printer?: PrinterOut; fill?: Fill | null }) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<PrinterDraft>(() => (printer ? seedDraft(printer) : emptyDraft()));
  const [errors, setErrors] = useState<DraftErrors>({});
  const [diagOpen, setDiagOpen] = useState(false);
  const [mqttOpen, setMqttOpen] = useState(false);
  const isAdmin = useAuth().can("admin");
  const [failures, setFailures] = useState<DiagnosticCheck[] | null>(null);
  const preflight = useDiagnostic();

  const [appliedFill, setAppliedFill] = useState<Fill | null | undefined>(null);
  if (fill !== appliedFill) {
    setAppliedFill(fill);
    if (fill) setDraft((prev) => ({ ...prev, ...fill.values }));
  }

  const createPrinter = useCreatePrinter();
  const updatePrinter = useUpdatePrinter(printer?.id ?? -1);
  const deletePrinter = useDeletePrinter({ silentError: true });
  const testPrinter = useTestPrinter(printer?.id ?? -1);
  const detectSerial = useDetectSerial();

  const saveMutation = printer ? updatePrinter : createPrinter;
  const busy = createPrinter.isPending || updatePrinter.isPending || deletePrinter.isPending;
  const idPrefix = printer ? `printer-${printer.id}` : "printer-new";

  function setField<K extends keyof PrinterDraft>(key: K, value: PrinterDraft[K]) {
    setDraft((prev) => ({ ...prev, [key]: value }));
    setErrors((prev) => (prev[key] ? { ...prev, [key]: undefined } : prev));
  }

  /** Serial is required on both create and update (mirrors the backend's
   * `PrinterCreate`/`PrinterUpdate` serial validator); name/host/access_code
   * are only required on create -- an existing printer's row already has
   * them, and a blank `access_code` on update means "keep the stored one".
   * Build volume is optional, but must be all-three-or-none: a partial fill
   * can't be turned into a valid `{x,y,z}` body. */
  function validate(): boolean {
    const next: DraftErrors = {};
    if (draft.serial.trim() === "") next.serial = t("settingsPrinterSetup.serialRequired");
    if (!printer) {
      if (draft.name.trim() === "") next.name = t("settingsPrinterSetup.nameRequired");
      if (draft.host.trim() === "") next.host = t("settingsPrinterSetup.hostRequired");
      if (draft.access_code.trim() === "") next.access_code = t("settingsPrinterSetup.codeRequired");
    }
    if (draft.wearCost.trim() !== "" && !(Number(draft.wearCost) >= 0)) {
      next.wearCost = t("settingsPrinterSetup.wearInvalid");
    }
    const volumeFilled = [draft.buildVolumeX, draft.buildVolumeY, draft.buildVolumeZ].filter(
      (v) => v.trim() !== "",
    ).length;
    if (volumeFilled > 0 && volumeFilled < 3) {
      next.buildVolume = t("settingsPrinterSetup.volumeInvalid");
    }
    setErrors(next);
    return Object.keys(next).length === 0;
  }

  /** `undefined` when all three fields are blank (create: let the server
   * seed from its model->volume map; update: leave the stored value
   * untouched) -- `validate()` above already blocked a partial fill. */
  function buildVolumeBody(): { x: number; y: number; z: number } | undefined {
    if (draft.buildVolumeX.trim() === "" && draft.buildVolumeY.trim() === "" && draft.buildVolumeZ.trim() === "") {
      return undefined;
    }
    return { x: Number(draft.buildVolumeX), y: Number(draft.buildVolumeY), z: Number(draft.buildVolumeZ) };
  }

  function detect() {
    detectSerial.mutate(
      { host: draft.host },
      {
        onSuccess: (result) => {
          if (result.serial) setField("serial", result.serial);
        },
      },
    );
  }

  /** New printers get a diagnostic preflight; failures offer Back / Save anyway
   * instead of blocking, and a failed/unreachable preflight never blocks. */
  function save() {
    if (!validate()) return;
    if (printer) return doSave();
    preflight.mutate(
      { adhoc: { host: draft.host, serial: draft.serial, access_code: draft.access_code, model: draft.model || null } },
      {
        onSuccess: (r) => {
          const bad = (r?.checks ?? []).filter((c) => c.status === "fail");
          if (bad.length > 0) setFailures(bad);
          else doSave();
        },
        onError: () => doSave(),
      },
    );
  }

  function doSave() {
    setFailures(null);
    const code = draft.access_code.trim();
    const buildVolume = buildVolumeBody();
    if (printer) {
      // PATCH: a blank access_code means "keep the stored one" -- the key
      // is left out of the body entirely so the backend's `exclude_unset`
      // handling never touches `access_code_enc`. Same idea for
      // `build_volume_mm`: omitted entirely when left blank.
      const body: PrinterUpdate = {
        name: draft.name,
        host: draft.host,
        serial: draft.serial,
        model: draft.model.trim() === "" ? null : draft.model,
        wear_cost_per_hour: draft.wearCost.trim() === "" ? null : Number(draft.wearCost),
      };
      if (code !== "") body.access_code = code;
      if (buildVolume) body.build_volume_mm = buildVolume;
      updatePrinter.mutate(body, { onSuccess: () => setField("access_code", "") });
    } else {
      // POST: `access_code` is a required field on `PrinterCreate` (a new
      // printer has no stored code to fall back to) -- `validate()` above
      // already blocked a blank one client-side, so this always sends a
      // real value. `build_volume_mm` is omitted when blank so the server's
      // model->volume seed logic applies.
      createPrinter.mutate(
        {
          name: draft.name,
          host: draft.host,
          serial: draft.serial,
          model: draft.model.trim() === "" ? null : draft.model,
          access_code: code,
          ...(buildVolume ? { build_volume_mm: buildVolume } : {}),
        },
        { onSuccess: () => setDraft(emptyDraft()) },
      );
    }
  }

  const base = printer ? seedDraft(printer) : null;
  /** Changed / was / reset props for a row (saved printers only). */
  const tr = (key: keyof PrinterDraft) =>
    base && draft[key] !== base[key]
      ? { changed: true, was: base[key] || "-", resetLabel: t("editorPage.reset"), onReset: () => setField(key, base[key]) }
      : {};
  const fieldError = (msg?: string) =>
    msg ? (
      <p role="alert" className="col-span-2 pb-1.5 text-xs text-destructive">
        {msg}
      </p>
    ) : null;

  return (
    <div className="@container space-y-4">
      <div className="grid items-stretch gap-4 @min-[60rem]:grid-cols-2">
        <SettingsCard title={t("settingsPrinterSetup.cardPrinter")} className={cn("h-full", STACK_NARROW)}>
          <SettingsRow label={t("settingsPrinterSetup.name")} width="full" controlId={`${idPrefix}-name`} {...tr("name")}>
            {(id) => <Input id={id} value={draft.name} onChange={(e) => setField("name", e.target.value)} disabled={busy} aria-invalid={Boolean(errors.name)} />}
          </SettingsRow>
          {fieldError(errors.name)}
          <SettingsRow label={t("settingsPrinterSetup.model")} width="full" controlId={`${idPrefix}-model`} {...tr("model")}>
            {(id) => (
              <select
                id={id}
                value={draft.model}
                onChange={(e) => setField("model", e.target.value)}
                disabled={busy}
                className={`${nativeSelectClass} w-full`}
              >
                <option value="">{t("settingsPrinterSetup.selectModel")}</option>
                {draft.model !== "" && !PRINTER_MODELS.some((g) => g.models.some((o) => o.value === draft.model)) ? (
                  <option value={draft.model}>{draft.model}</option>
                ) : null}
                {PRINTER_MODELS.map((g) => (
                  <optgroup key={g.group} label={g.group}>
                    {g.models.map((o) => (
                      <option key={o.value} value={o.value}>
                        {o.label}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </select>
            )}
          </SettingsRow>
        </SettingsCard>

        <SettingsCard
          title={t("settingsPrinterSetup.cardConnection")}
          className={cn("h-full", STACK_NARROW)}
          actions={
            <div className="flex items-center gap-2">
              <span
                data-testid="connection-status"
                className={cn(
                  "rounded-full border px-2 py-px text-[11px] font-semibold whitespace-nowrap",
                  testPrinter.isPending
                    ? "border-border text-muted-foreground"
                    : testPrinter.data
                      ? testPrinter.data.ok
                        ? "border-success/40 bg-success/10 text-success"
                        : "border-destructive/40 bg-destructive/10 text-destructive"
                      : "border-border text-muted-foreground",
                )}
              >
                {testPrinter.isPending
                  ? t("settingsPrinterSetup.statusTesting")
                  : testPrinter.data
                    ? testPrinter.data.ok
                      ? t("settingsPrinterSetup.statusOk")
                      : t("settingsPrinterSetup.statusFail")
                    : t("settingsPrinterSetup.statusIdle")}
              </span>
              {printer ? (
                <Button type="button" variant="outline" size="sm" disabled={busy || testPrinter.isPending} onClick={() => testPrinter.mutate()}>
                  {testPrinter.isPending ? t("settingsPrinterSetup.testing") : t("settingsPrinterSetup.test")}
                </Button>
              ) : null}
            </div>
          }
        >
          <SettingsRow label={t("settingsPrinterSetup.host")} width="full" controlId={`${idPrefix}-host`} {...tr("host")}>
            {(id) => (
              <Input id={id} value={draft.host} placeholder="192.168.1.50" onChange={(e) => setField("host", e.target.value)} disabled={busy} aria-invalid={Boolean(errors.host)} />
            )}
          </SettingsRow>
          {fieldError(errors.host)}
          <SettingsRow label={t("settingsPrinterSetup.serial")} width="full" controlId={`${idPrefix}-serial`} {...tr("serial")}>
            {(id) => (
              <div className="flex gap-1.5">
                <Input id={id} value={draft.serial} onChange={(e) => setField("serial", e.target.value)} disabled={busy} aria-invalid={Boolean(errors.serial)} />
                <Button type="button" variant="outline" disabled={busy || detectSerial.isPending || draft.host.trim() === ""} onClick={detect}>
                  {detectSerial.isPending ? t("settingsPrinterSetup.detecting") : t("settingsPrinterSetup.detect")}
                </Button>
              </div>
            )}
          </SettingsRow>
          {fieldError(errors.serial)}
          {detectSerial.isError ? fieldError(detectSerial.error instanceof ApiError ? detectSerial.error.detail : t("settingsPrinterSetup.detectError")) : null}
          {detectSerial.data ? (
            <p
              role={detectSerial.data.serial ? undefined : "alert"}
              className={cn("col-span-2 pb-1.5 text-xs", detectSerial.data.serial ? "text-success" : "text-destructive")}
            >
              {detectSerial.data.detail}
            </p>
          ) : null}
          <SettingsRow label={t("settingsPrinterSetup.accessCode")} width="full" controlId={`${idPrefix}-access-code`}>
            {(id) => (
              <Input
                id={id}
                type="password"
                value={draft.access_code}
                placeholder={printer?.access_code_set ? t("settingsPrinterSetup.unchanged") : t("settingsPrinterSetup.lanCode")}
                onChange={(e) => setField("access_code", e.target.value)}
                disabled={busy}
                autoComplete="new-password"
                aria-invalid={Boolean(errors.access_code)}
              />
            )}
          </SettingsRow>
          {fieldError(errors.access_code)}
        </SettingsCard>

        <SettingsCard title={t("settingsPrinterSetup.volume")} className={cn("h-full", STACK_NARROW, !printer && "@min-[60rem]:col-span-2")}>
          {(["X", "Y", "Z"] as const).map((axis) => {
            const key = `buildVolume${axis}` as const;
            return (
              <SettingsRow key={axis} label={t(`settingsPrinterSetup.volume${axis}`)} controlId={`${idPrefix}-volume-${axis.toLowerCase()}`} {...tr(key)}>
                {(id) => (
                  <Input id={id} type="number" value={draft[key]} onChange={(e) => setField(key, e.target.value)} disabled={busy} aria-invalid={Boolean(errors.buildVolume)} />
                )}
              </SettingsRow>
            );
          })}
          {fieldError(errors.buildVolume)}
        </SettingsCard>

        {printer ? (
          <SettingsCard title={t("settingsPrinterSetup.cardCosts")} className={cn("h-full", STACK_NARROW)}>
            <SettingsRow label={t("settingsPrinterSetup.wear")} controlId={`${idPrefix}-wear`} {...tr("wearCost")}>
              {(id) => (
                <Input id={id} type="number" min={0} step="any" value={draft.wearCost} onChange={(e) => setField("wearCost", e.target.value)} disabled={busy} aria-invalid={Boolean(errors.wearCost)} />
              )}
            </SettingsRow>
            {errors.wearCost ? fieldError(errors.wearCost) : <p className="col-span-2 pb-1.5 text-xs text-muted-foreground">{t("settingsPrinterSetup.wearHint")}</p>}
          </SettingsCard>
        ) : null}
      </div>

      {printer ? <PrinterCameraSection printer={printer} /> : null}
      {printer ? <PrinterPlateCheckSection printer={printer} /> : null}
      {printer ? <PrinterDetectionSection printer={printer} /> : null}

      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" onClick={save} disabled={busy || preflight.isPending || failures !== null}>
          {saveMutation.isPending
            ? t("settingsPrinterSetup.saving")
            : preflight.isPending
              ? t("settingsPrinterSetup.checking")
              : printer
                ? t("settingsPrinterSetup.saveChanges")
                : t("settingsPrinterSetup.add")}
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={busy || (printer ? false : !draft.host.trim() || !draft.serial.trim() || !draft.access_code.trim())}
          onClick={() => setDiagOpen(true)}
        >
          {t("settingsPrinterSetup.diagnostic")}
        </Button>
        {printer ? (
          <>
            {isAdmin ? (
              <>
                <Button type="button" variant="outline" disabled={busy} onClick={() => setMqttOpen(true)}>
                  {t("settingsPrinterSetup.mqttDebug")}
                </Button>
                <MqttDebugModal printerId={printer.id} printerName={printer.name} open={mqttOpen} onOpenChange={setMqttOpen} />
              </>
            ) : null}
            <ConfirmDialog
              trigger={
                <Button type="button" variant="destructive" size="sm" disabled={busy}>
                  <Trash2Icon className="size-3.5" />
                  {t("common.delete")}
                </Button>
              }
              title={t("settingsPrinterSetup.deleteTitle", { name: printer.name })}
              description={t("settingsPrinterSetup.deleteDesc")}
              confirmLabel={t("common.delete")}
              destructive
              onConfirm={() => deletePrinter.mutate(printer.id)}
            />
          </>
        ) : null}
      </div>

      {failures ? (
        <div role="alert" className="space-y-2 rounded-md border border-destructive/40 p-3">
          <p className="text-sm font-medium text-destructive">{t("settingsPrinterSetup.checksFailed")}</p>
          <DiagnosticChecks checks={failures} />
          <div className="flex gap-2">
            <Button type="button" variant="outline" size="sm" onClick={() => setFailures(null)}>
              {t("settingsPrinterSetup.back")}
            </Button>
            <Button type="button" size="sm" onClick={doSave}>
              {t("settingsPrinterSetup.saveAnyway")}
            </Button>
          </div>
        </div>
      ) : null}
      <DiagnosticModal
        open={diagOpen}
        onOpenChange={setDiagOpen}
        printerId={printer && draft.access_code.trim() === "" ? printer.id : undefined}
        adhoc={{ host: draft.host, serial: draft.serial, access_code: draft.access_code, model: draft.model || null }}
      />

      {saveMutation.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {saveMutation.error instanceof ApiError ? saveMutation.error.detail : t("settingsPrinterSetup.saveError")}
        </p>
      ) : null}
      {saveMutation.isSuccess ? <p className="text-sm text-success">{t("settingsPrinterSetup.saved")}</p> : null}

      {deletePrinter.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {deletePrinter.error instanceof ApiError ? deletePrinter.error.detail : t("settingsPrinterSetup.deleteError")}
        </p>
      ) : null}

      {testPrinter.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {testPrinter.error instanceof ApiError ? testPrinter.error.detail : t("settingsPrinterSetup.testError")}
        </p>
      ) : null}
      {printer ? <PlugConfig printerId={printer.id} /> : null}
      {testPrinter.data ? (
        <p role={testPrinter.data.ok ? undefined : "alert"} className={testPrinter.data.ok ? "text-sm text-success" : "text-sm text-destructive"}>
          {testPrinter.data.detail}
          {testPrinter.data.gcode_state ? ` (${t("settingsPrinterSetup.state", { state: testPrinter.data.gcode_state })})` : ""}
        </p>
      ) : null}
    </div>
  );
}
