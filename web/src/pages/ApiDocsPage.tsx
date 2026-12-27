/** `/api-docs`: the key API, rendered from its own OpenAPI schema. */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowLeftIcon, ChevronRightIcon, ExternalLinkIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { usePrinters } from "@/api/printers";
import type { PrinterOut } from "@/api/types";
import { KeyBox } from "@/components/api-docs/KeyBox";
import { API_BASE, groupsOf, type Group, type OpenApi } from "@/components/api-docs/openapi";
import { OperationRow } from "@/components/api-docs/OperationRow";
import { useApiKeyCheck, type ApiKeyCheck } from "@/components/api-docs/useApiKeyCheck";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { PageContainer } from "@/components/ui/page-container";
import { Skeleton } from "@/components/ui/skeleton";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { cn } from "@/lib/utils";

const SCHEMA_URL = `${API_BASE}/openapi.json`;
const NO_PRINTERS: PrinterOut[] = [];

async function fetchSchema({ signal }: { signal: AbortSignal }): Promise<OpenApi> {
  const response = await fetch(SCHEMA_URL, { credentials: "omit", signal });
  if (!response.ok) throw new Error(String(response.status));
  return (await response.json()) as OpenApi;
}

export function ApiDocsPage() {
  const { t } = useTranslation();
  useDocumentTitle(t("apiDocs.title"));
  const schema = useQuery({ queryKey: ["ext-v2", "openapi"], queryFn: fetchSchema });
  const printers = usePrinters().data ?? NO_PRINTERS;
  const apiKey = useApiKeyCheck();
  const doc = schema.data;

  return (
    <PageContainer className="space-y-4">
      <Link to="/settings" search={{ tab: "api" }} className="inline-flex items-center gap-1 text-sm text-primary">
        <ArrowLeftIcon className="size-4" aria-hidden /> {t("apiDocs.back")}
      </Link>
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold tracking-tight">{t("apiDocs.title")}</h1>
          <p className="text-muted-foreground">
            {doc && <>{t("apiDocs.version", { version: doc.info.version })} · </>}
            <code className="font-mono text-[0.93em] break-all">
              {window.location.origin}
              {API_BASE}
            </code>
          </p>
        </div>
        <Button asChild variant="outline" size="lg">
          <a href={SCHEMA_URL} target="_blank" rel="noreferrer">
            <ExternalLinkIcon aria-hidden /> openapi.json
          </a>
        </Button>
      </header>
      <KeyBox apiKey={apiKey} printers={printers} />
      {doc ? (
        groupsOf(doc).map((group) => (
          <GroupCard key={group.name} group={group} doc={doc} apiKey={apiKey} printers={printers} />
        ))
      ) : schema.isError ? (
        <div role="alert" className="flex flex-wrap items-center gap-3">
          <p className="text-destructive">{t("apiDocs.loadError")}</p>
          <Button type="button" variant="outline" onClick={() => void schema.refetch()}>
            {t("common.retry")}
          </Button>
        </div>
      ) : (
        <div role="status" aria-label={t("apiDocs.loading")} className="space-y-4">
          <Skeleton className="h-14 w-full rounded-xl" />
          <Skeleton className="h-56 w-full rounded-xl" />
        </div>
      )}
    </PageContainer>
  );
}

function GroupCard({
  group,
  doc,
  apiKey,
  printers,
}: {
  group: Group;
  doc: OpenApi;
  apiKey: ApiKeyCheck;
  printers: PrinterOut[];
}) {
  const [open, setOpen] = useState(group.name !== "Library");
  return (
    <Card className="gap-0 py-0">
      <h2>
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex w-full cursor-pointer items-center gap-3 px-4 py-3 text-left outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:ring-inset"
        >
          <span className="text-base font-semibold">{group.name}</span>
          <span className="min-w-0 flex-1 text-sm text-muted-foreground">{group.description}</span>
          <span className="text-sm text-muted-foreground">{group.operations.length}</span>
          <ChevronRightIcon className={cn("size-4 text-muted-foreground", open && "rotate-90")} aria-hidden />
        </button>
      </h2>
      {/* Hidden rather than removed, so opened rows keep what was typed. */}
      <ul hidden={!open}>
        {group.operations.map((op) => (
          <OperationRow key={`${op.method} ${op.path}`} op={op} doc={doc} apiKey={apiKey} printers={printers} />
        ))}
      </ul>
    </Card>
  );
}
