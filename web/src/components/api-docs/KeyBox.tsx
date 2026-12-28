/** Where the key is pasted, and what it can do. */
import { useRef, useState } from "react";
import { LockIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { PrinterOut } from "@/api/types";
import { ExpiryText } from "@/components/ExpiryText";
import { ALL_SCOPES, scopeNameKey } from "@/components/settings/apiKeyAreas";
import { CreateKeyDialog } from "@/components/settings/CreateKeyDialog";
import { ScopeChip } from "@/components/api-docs/parts";
import type { ApiKeyCheck, KeyInfo } from "@/components/api-docs/useApiKeyCheck";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { formatDate } from "@/lib/format";
import { cn } from "@/lib/utils";


export function KeyBox({ apiKey, printers }: { apiKey: ApiKeyCheck; printers: PrinterOut[] }) {
  const { t } = useTranslation();
  const { key, result, change, check } = apiKey;
  const [creating, setCreating] = useState(false);
  const pasting = useRef(false);
  const info = result.status === "ok" ? result.info : null;
  const recheck = () => {
    if (result.status === "idle" || result.status === "unchecked") void check(key);
  };

  return (
    <Card className="gap-3 overflow-visible p-4">
      <div className="flex flex-wrap items-center gap-x-2.5">
        <label htmlFor="docs-api-key" className="flex items-center gap-1.5 font-semibold">
          <LockIcon className="size-4" aria-hidden /> {t("apiDocs.key")}
        </label>
        <span className="text-sm text-muted-foreground">{t("apiDocs.keyHint")}</span>
      </div>
      <div className="flex flex-wrap gap-2">
        <Input
          id="docs-api-key"
          type="password"
          autoComplete="off"
          spellCheck={false}
          className="h-9 w-auto flex-[1_1_16rem] font-mono"
          placeholder={t("apiDocs.keyPlaceholder")}
          value={key}
          onPaste={() => (pasting.current = true)}
          onChange={(e) => {
            if (pasting.current) void check(e.target.value);
            else change(e.target.value);
            pasting.current = false;
          }}
          onBlur={recheck}
          onKeyDown={(e) => {
            if (e.key === "Enter") recheck();
          }}
        />
        <Button type="button" variant="outline" size="lg" className="w-24" disabled={!key} onClick={() => change("")}>
          {t("apiDocs.clear")}
        </Button>
        <Button type="button" variant="outline" size="lg" className="w-28" onClick={() => setCreating(true)}>
          {t("apiDocs.createKey")}
        </Button>
      </div>
      <div className="flex flex-col gap-2">
        <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(15rem,100%),1fr))] gap-1.5" aria-label={t("apiDocs.scopesLabel")}>
          {ALL_SCOPES.map((scope) => (
            <li key={scope} className="grid">
              <ScopeChip
                check
                className={cn("h-auto min-h-6 min-w-0 justify-start gap-1.5 px-2 whitespace-normal", !info && "border-dashed")}
                state={!info ? "plain" : info.scopes.includes(scope) ? "held" : "lacking"}
              >
                <span className="min-w-0 flex-1 text-left">{t(scopeNameKey(scope))}</span>
                <code className="w-[4.5rem] shrink-0 text-left font-mono text-muted-foreground">{scope}</code>
              </ScopeChip>
            </li>
          ))}
        </ul>
        <div role="status" className="min-h-5 min-w-0 text-sm text-muted-foreground">
          {info ? (
            <Note info={info} printers={printers} />
          ) : result.status === "expired" ? (
            <span className="text-destructive">{t("apiDocs.expiredKey", { date: formatDate(result.at) })}</span>
          ) : result.status === "wrong" ? (
            <span className="text-destructive">{t("apiDocs.wrongKey")}</span>
          ) : result.status === "unchecked" ? (
            <span className="text-warning">{t("apiDocs.unchecked")}</span>
          ) : result.status === "checking" ? (
            t("apiDocs.checking")
          ) : key ? (
            t("apiDocs.notChecked")
          ) : (
            t("apiDocs.noKey")
          )}
        </div>
      </div>
      <CreateKeyDialog open={creating} onOpenChange={setCreating} onCreated={(secret) => void check(secret)} />
    </Card>
  );
}

function Note({ info, printers }: { info: KeyInfo; printers: PrinterOut[] }) {
  const { t } = useTranslation();
  const ids = info.printer_ids;
  const name = (id: number) => printers.find((p) => p.id === id)?.name ?? t("apiDocs.printerFallback", { id });
  return (
    <>
      {!ids ? (
        t("apiDocs.allPrinters")
      ) : ids.length === 1 ? (
        t("apiDocs.onlyOne", { a: name(ids[0]) })
      ) : ids.length === 2 ? (
        t("apiDocs.onlyTwo", { a: name(ids[0]), b: name(ids[1]) })
      ) : (
        <>
          <Popover>
            <PopoverTrigger className="cursor-pointer rounded underline underline-offset-2 outline-none focus-visible:ring-3 focus-visible:ring-ring/50">
              {t("apiDocs.onlySome", { count: ids.length, total: Math.max(printers.length, ids.length) })}
            </PopoverTrigger>
            <PopoverContent align="start" className="w-auto max-w-60 gap-1">
              <ul>
                {ids.map((id) => (
                  <li key={id} className="break-words">
                    {name(id)}
                  </li>
                ))}
              </ul>
            </PopoverContent>
          </Popover>
          .
        </>
      )}{" "}
      <ExpiryText expiresAt={info.expires_at} period />
    </>
  );
}
