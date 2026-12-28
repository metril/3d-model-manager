/** "Create API key" dialog and the show-once secret, shared by Settings and the API docs. */
import { useEffect, useState, type ReactNode } from "react";
import { CheckIcon, CopyIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { ApiError } from "@/api/client";
import { useCreateApiKey, type ApiKeyMintOut, type ApiKeyScope } from "@/api/apiKeys";
import { usePrinters } from "@/api/printers";
import { MCP_AREAS, MODEL_SCOPES, PRINTER_SCOPES, type McpArea } from "@/components/settings/apiKeyAreas";
import { PrinterPick } from "@/components/settings/PrinterPick";
import { ScopeRow } from "@/components/settings/scopeRows";
import { Button } from "@/components/ui/button";
import { DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";
import { cn } from "@/lib/utils";

export type Minted = Pick<ApiKeyMintOut, "label" | "key">;

const isArea = (scope: ApiKeyScope) => MCP_AREAS.includes(scope as McpArea);

const EXPIRY_OPTIONS: { value: string; labelKey: string }[] = [
  { value: "", labelKey: "apiKeys.expiry.never" },
  { value: "30", labelKey: "apiKeys.expiry.d30" },
  { value: "90", labelKey: "apiKeys.expiry.d90" },
  { value: "365", labelKey: "apiKeys.expiry.y1" },
];

export function CreateKeyDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Gets the new secret; the dialog still shows it for copying. */
  onCreated?: (secret: string) => void;
}) {
  const { t } = useTranslation();
  const [minted, setMinted] = useState<Minted | null>(null);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  // The form (and any minted secret) must not outlive the dialog.
  function change(next: boolean) {
    if (!next) {
      setMinted(null);
      setDirty(false);
      setBusy(false);
    }
    onOpenChange(next);
  }
  return (
    <FormDialog
      open={open}
      onOpenChange={change}
      dirty={dirty && !minted}
      busy={busy || minted !== null}
      showCloseButton={minted === null}
      className={cn("max-h-[90vh] overflow-y-auto", minted ? "sm:max-w-lg" : "sm:max-w-[min(48rem,calc(100%-2rem))]")}
    >
      <DialogHeader>
        <DialogTitle>{minted ? t("apiKeys.created", { label: minted.label }) : t("apiKeys.createTitle")}</DialogTitle>
        <DialogDescription>{minted ? t("apiKeys.copyNow") : t("apiKeys.createDesc")}</DialogDescription>
      </DialogHeader>
      {minted ? (
        <MintedKey secret={minted.key} onDismiss={() => change(false)} />
      ) : (
        <CreateForm
          onDirty={setDirty}
          onBusy={setBusy}
          onMinted={(m) => {
            setMinted(m);
            setDirty(false);
            onCreated?.(m.key);
          }}
        />
      )}
    </FormDialog>
  );
}

function CreateForm({
  onDirty,
  onBusy,
  onMinted,
}: {
  onDirty: (dirty: boolean) => void;
  onBusy: (busy: boolean) => void;
  onMinted: (minted: Minted) => void;
}) {
  const { t } = useTranslation();
  const [label, setLabel] = useState("");
  const [scopes, setScopes] = useState<ApiKeyScope[]>(["read"]);
  const [printerIds, setPrinterIds] = useState<number[]>([]);
  const [expiry, setExpiry] = useState("");
  const [rate, setRate] = useState("");
  const create = useCreateApiKey();
  const printers = usePrinters();

  // Tell the dialog about unsaved edits / an in-flight create so closing is guarded.
  useEffect(() => {
    onDirty(label !== "" || rate !== "" || expiry !== "" || printerIds.length > 0 || scopes.length !== 1 || scopes[0] !== "read");
  }, [label, rate, expiry, printerIds, scopes, onDirty]);
  useEffect(() => {
    onBusy(create.isPending);
  }, [create.isPending, onBusy]);

  // An area needs `library`: ticking one ticks it, unticking it clears them.
  function setScope(scope: ApiKeyScope, on: boolean) {
    create.reset();
    setScopes((cur) => {
      if (on) return [...new Set<ApiKeyScope>([...cur, scope, ...(isArea(scope) ? ["library" as const] : [])])];
      return cur.filter((s) => s !== scope && !(scope === "library" && isArea(s)));
    });
  }

  const has = (scope: ApiKeyScope) => scopes.includes(scope);
  const printerScoped = has("read") || has("control") || has("queue");
  const can = has("control") ? (has("queue") ? "both" : "control") : has("queue") ? "queue" : "none";

  function submit() {
    // As the picker shows it: a printer that has gone since it was ticked is left out.
    const limit = printerScoped ? printerIds.filter((id) => printers.data?.some((p) => p.id === id)) : [];
    create.mutate(
      {
        label: label.trim(),
        scopes,
        printer_ids: limit.length ? limit : null,
        expires_in_days: expiry ? Number(expiry) : null,
        rate_limit_per_min: rate ? Number(rate) : null,
      },
      {
        onSuccess: (r) => onMinted(r),
      },
    );
  }

  const section = (id: string, title: string, list: ApiKeyScope[], end?: ReactNode) => (
    <div role="group" aria-labelledby={id}>
      {/* The same height with a control at its end or without. */}
      <div className="-mx-4 flex h-11 items-center justify-between gap-2 border-y bg-secondary px-4">
        <h3 id={id} className="min-w-0 text-[13px] leading-[18px] font-semibold min-[360px]:text-sm sm:text-[15px]">
          {title}
        </h3>
        {end}
      </div>
      <div className="divide-y">
        {list.map((s) => (
          <ScopeRow key={s} id={`api-key-scope-${s}`} scope={s} checked={has(s)} onChange={(on) => setScope(s, on)} />
        ))}
      </div>
    </div>
  );

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-[minmax(0,1fr)_110px_110px]">
        <div className="col-span-2 flex min-w-0 flex-col gap-1.5 sm:col-span-1">
          <Label htmlFor="api-key-label">{t("apiKeys.keyLabel")}</Label>
          <Input
            id="api-key-label"
            placeholder={t("apiKeys.labelPlaceholder")}
            value={label}
            onChange={(e) => {
              create.reset();
              setLabel(e.target.value);
            }}
            disabled={create.isPending}
          />
        </div>
        <div className="flex min-w-0 flex-col gap-1.5">
          <Label htmlFor="api-key-expiry">{t("apiKeys.expires")}</Label>
          <select
            id="api-key-expiry"
            className={cn(nativeSelectClass, "w-full")}
            value={expiry}
            onChange={(e) => setExpiry(e.target.value)}
          >
            {EXPIRY_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {t(o.labelKey)}
              </option>
            ))}
          </select>
        </div>
        <div className="flex min-w-0 flex-col gap-1.5">
          <Label htmlFor="api-key-rate">{t("apiKeys.rateLimit")}</Label>
          <Input
            id="api-key-rate"
            type="number"
            min={1}
            max={6000}
            placeholder="120"
            value={rate}
            onChange={(e) => setRate(e.target.value)}
          />
        </div>
      </div>
      <div>
        {section("api-key-models", t("apiKeys.modelsSection"), MODEL_SCOPES)}
        {section(
          "api-key-printers",
          t("apiKeys.printersSection"),
          PRINTER_SCOPES,
          printers.data && printers.data.length > 0 && (
            <PrinterPick
              printers={printers.data}
              value={printerIds}
              onChange={setPrinterIds}
              // Hidden, it keeps its space.
              className={cn(
                "w-[120px] pr-1.5 pl-2 text-xs min-[360px]:w-[150px] min-[360px]:pr-2 min-[360px]:pl-2.5 min-[360px]:text-[13px] sm:w-40 sm:text-sm",
                !printerScoped && "invisible")}
            />
          ),
        )}
      </div>
      <DialogFooter className="-mt-4 flex-col gap-2.5 sm:items-center sm:justify-between">
        {create.isError ? (
          <p role="alert" className="min-w-0 break-words text-destructive">
            {create.error instanceof ApiError ? create.error.detail : t("apiKeys.createError")}
          </p>
        ) : (
          <p role="status" className="min-h-10 min-w-0 text-muted-foreground min-[360px]:min-h-0">
            {t(`apiKeys.can.${can}`)}
          </p>
        )}
        <Button type="button" className="shrink-0 sm:w-[110px]" disabled={create.isPending || !label.trim() || scopes.length === 0} onClick={submit}>
          {create.isPending ? t("apiKeys.creating") : t("apiKeys.create")}
        </Button>
      </DialogFooter>
    </div>
  );
}

export function MintedKey({ secret, onDismiss }: { secret: string; onDismiss: () => void }) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  function copy() {
    void navigator.clipboard.writeText(secret).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    });
  }
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <code aria-label={t("apiKeys.newKey")} className="min-w-0 flex-1 truncate rounded bg-muted px-2 py-1.5 font-mono text-xs">
          {secret}
        </code>
        <Button type="button" size="sm" variant="outline" className="w-24" onClick={copy}>
          {copied ? <CheckIcon /> : <CopyIcon />} {t(copied ? "apiKeys.copied" : "apiKeys.copy")}
        </Button>
      </div>
      <DialogFooter>
        <Button type="button" onClick={onDismiss}>
          {t("apiKeys.done")}
        </Button>
      </DialogFooter>
    </div>
  );
}
