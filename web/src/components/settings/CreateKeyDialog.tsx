/** "Create API key" dialog and the show-once secret, shared by Settings and the API docs. */
import { useEffect, useState } from "react";
import { CheckIcon, CopyIcon, TerminalIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { ApiError } from "@/api/client";
import { useCreateApiKey, type ApiKeyMintOut, type ApiKeyScope } from "@/api/apiKeys";
import { usePrinters } from "@/api/printers";
import { MCP_AREAS, type McpArea } from "@/components/settings/apiKeyAreas";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";

const SCOPES: ApiKeyScope[] = ["read", "control", "queue", "upload", "library"];

// `library` combines only with `read` and the MCP areas, which need it (the
// API answers 422 otherwise).
function excluded(scope: ApiKeyScope, chosen: ApiKeyScope[]): boolean {
  if (scope === "read") return false;
  if (scope === "library") return chosen.some((s) => s === "control" || s === "queue" || s === "upload");
  return chosen.includes("library");
}

export type Minted = Pick<ApiKeyMintOut, "label" | "key" | "scopes">;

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
      className="max-h-[90vh] overflow-y-auto sm:max-w-lg"
    >
      <DialogHeader>
        <DialogTitle>{minted ? t("apiKeys.created", { label: minted.label }) : t("apiKeys.createTitle")}</DialogTitle>
        <DialogDescription>{minted ? t("apiKeys.copyNow") : t("apiKeys.createDesc")}</DialogDescription>
      </DialogHeader>
      {minted ? (
        <MintedKey secret={minted.key} scopes={minted.scopes} onDismiss={() => change(false)} />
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

  function toggle<T>(list: T[], value: T): T[] {
    return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
  }

  function toggleScope(scope: ApiKeyScope) {
    setScopes((cur) => {
      const next = toggle(cur, scope);
      return next.includes("library") ? next : next.filter((s) => !MCP_AREAS.includes(s as McpArea));
    });
  }

  function submit() {
    create.mutate(
      {
        label: label.trim(),
        scopes,
        printer_ids: printerIds.length ? printerIds : null,
        expires_in_days: expiry ? Number(expiry) : null,
        rate_limit_per_min: rate ? Number(rate) : null,
      },
      {
        onSuccess: (r) => onMinted(r),
      },
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="api-key-label">{t("apiKeys.keyLabel")}</Label>
        <Input
          id="api-key-label"
          placeholder={t("apiKeys.labelPlaceholder")}
          value={label}
          onChange={(e) => setLabel(e.target.value)}
          disabled={create.isPending}
        />
      </div>
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">{t("apiKeys.scopes")}</legend>
        {SCOPES.map((s) => (
          <div key={s} className="flex items-start gap-2">
            <Checkbox
              id={`api-key-scope-${s}`}
              checked={scopes.includes(s)}
              disabled={excluded(s, scopes)}
              onCheckedChange={() => toggleScope(s)}
            />
            <Label htmlFor={`api-key-scope-${s}`} className="flex flex-col items-start gap-0">
              <span>{t(`apiKeys.scope.${s}.label`)}</span>
              <span className="text-xs font-normal text-muted-foreground">{t(`apiKeys.scope.${s}.hint`)}</span>
            </Label>
          </div>
        ))}
        <div className="space-y-2 pl-6">
          {MCP_AREAS.map((a) => (
            <div key={a} className="flex items-center gap-2">
              <Checkbox
                id={`api-key-scope-${a}`}
                checked={scopes.includes(a)}
                disabled={!scopes.includes("library")}
                onCheckedChange={() => toggleScope(a)}
              />
              <Label htmlFor={`api-key-scope-${a}`}>{t(`apiKeys.area.${a}`)}</Label>
            </div>
          ))}
          <p className="text-xs text-muted-foreground">{t("apiKeys.neverPrints")}</p>
        </div>
      </fieldset>
      {printers.data && printers.data.length > 0 && (
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">{t("apiKeys.printerAllowlist")}</legend>
          <p className="text-xs text-muted-foreground">{t("apiKeys.allowlistHint")}</p>
          {printers.data.map((p) => (
            <div key={p.id} className="flex items-center gap-2">
              <Checkbox
                id={`api-key-printer-${p.id}`}
                checked={printerIds.includes(p.id)}
                onCheckedChange={() => setPrinterIds((cur) => toggle(cur, p.id))}
              />
              <Label htmlFor={`api-key-printer-${p.id}`}>{p.name}</Label>
            </div>
          ))}
        </fieldset>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="api-key-expiry">{t("apiKeys.expires")}</Label>
          <select
            id="api-key-expiry"
            className={nativeSelectClass}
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
        <div className="flex flex-col gap-1.5">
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
      <DialogFooter>
        <Button type="button" disabled={create.isPending || !label.trim() || scopes.length === 0} onClick={submit}>
          {create.isPending ? t("apiKeys.creating") : t("apiKeys.create")}
        </Button>
      </DialogFooter>
      {create.isError && (
        <p role="alert" className="text-sm text-destructive">
          {create.error instanceof ApiError ? create.error.detail : t("apiKeys.createError")}
        </p>
      )}
    </div>
  );
}

export function MintedKey({
  secret,
  scopes,
  onDismiss,
}: {
  secret: string;
  scopes: ApiKeyScope[];
  onDismiss: () => void;
}) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState<"key" | "curl" | null>(null);
  function copy(what: "key" | "curl") {
    // An example the key is allowed to call.
    const path = scopes.includes("read") ? "printers" : scopes.includes("library") ? "library/models" : "ping";
    const text =
      what === "key" ? secret : `curl -H "X-API-Key: ${secret}" "${window.location.origin}/api/ext/v2/${path}"`;
    void navigator.clipboard.writeText(text).then(() => {
      setCopied(what);
      window.setTimeout(() => setCopied(null), 1500);
    });
  }
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <code aria-label={t("apiKeys.newKey")} className="min-w-0 flex-1 truncate rounded bg-muted px-2 py-1.5 font-mono text-xs">
          {secret}
        </code>
        <Button type="button" size="sm" variant="outline" onClick={() => copy("key")}>
          {copied === "key" ? (
            <>
              <CheckIcon /> {t("apiKeys.copied")}
            </>
          ) : (
            <>
              <CopyIcon /> {t("apiKeys.copy")}
            </>
          )}
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={() => copy("curl")}>
          {copied === "curl" ? (
            <>
              <CheckIcon /> {t("apiKeys.copiedCurl")}
            </>
          ) : (
            <>
              <TerminalIcon /> {t("apiKeys.copyCurl")}
            </>
          )}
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
