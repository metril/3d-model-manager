/** One route: the summary line, and its details once opened. */
import { useState } from "react";
import { ChevronRightIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { PrinterOut } from "@/api/types";
import type { OpenApi, Operation } from "@/components/api-docs/openapi";
import { OperationDetails } from "@/components/api-docs/OperationDetails";
import { MethodBadge, Path, ScopeChip } from "@/components/api-docs/parts";
import type { ApiKeyCheck } from "@/components/api-docs/useApiKeyCheck";
import { cn } from "@/lib/utils";

export function OperationRow({
  op,
  doc,
  apiKey,
  printers,
}: {
  op: Operation;
  doc: OpenApi;
  apiKey: ApiKeyCheck;
  printers: PrinterOut[];
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const { result } = apiKey;
  const state =
    result.status !== "ok" ? "plain" : op.scope === "any" || result.info.scopes.includes(op.scope) ? "held" : "lacking";
  return (
    <li className="border-t border-border">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="grid w-full cursor-pointer grid-cols-[4rem_minmax(0,1fr)_4rem_1rem] items-center gap-2 px-4 py-2 text-left outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:ring-inset sm:gap-3"
      >
        <MethodBadge method={op.method} />
        <span className="flex min-w-0 flex-wrap gap-x-4">
          <span className="min-w-0 flex-[0_1_27rem]">
            <Path path={op.path} />
          </span>
          <span className="min-w-0 flex-[1_1_14rem] text-muted-foreground">{op.summary}</span>
        </span>
        <ScopeChip state={state}>{op.scope === "any" ? t("apiDocs.anyKey") : op.scope}</ScopeChip>
        <ChevronRightIcon className={cn("size-4 text-muted-foreground", open && "rotate-90")} aria-hidden />
      </button>
      {open && <OperationDetails op={op} doc={doc} apiKey={apiKey} printers={printers} />}
    </li>
  );
}
