import { useState, type ReactNode } from "react";
import { TriangleRightIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useCanEditSource, useDesignSource } from "@/api/designSources";
import { CopyableHash } from "@/components/model-detail/CopyableHash";
import { DesignSourceDetails } from "@/components/model-detail/explorer/DesignSourceDetails";
import { DesignSourceDialog } from "@/components/model-detail/explorer/DesignSourceDialog";
import { EmbeddedSettingsSummary } from "@/components/model-detail/EmbeddedSettingsSummary";
import { fileMetaLine } from "@/components/model-detail/explorer/fileMeta";
import { useExplorerOptional } from "@/components/model-detail/explorer/explorerContext";
import { baseName } from "@/components/model-detail/explorer/tree";
import { EntityTags } from "@/components/tags/EntityTags";
import { Button } from "@/components/ui/button";
import { formatDateTime, humanizeBytes } from "@/lib/format";
import type { FileOut, ModelDetail } from "@/api/types";

function Field({ label, children, wide }: { label: string; children: ReactNode; wide?: boolean }) {
  return (
    <div className={wide ? "col-span-full min-w-0" : "min-w-0"}>
      <dt className="text-[11px] tracking-wide text-muted-foreground uppercase">{label}</dt>
      <dd className="mt-0.5 min-w-0 text-[13px] [overflow-wrap:anywhere]">{children}</dd>
    </div>
  );
}

/** `pod.stl` -> `pod`: the plate lists parts by name, the extension is noise. */
const partLabel = (name: string) => name.replace(/\.[a-z0-9]{2,4}$/i, "");

/** A name that jumps to its file in the explorer, or plain text when there is nothing to jump to. */
function Reveal({ label, fileId, suffix }: { label: string; fileId: number | null; suffix?: string }) {
  const { t } = useTranslation();
  const explorer = useExplorerOptional();
  const text = suffix ? `${label} ${suffix}` : label;
  if (fileId === null || !explorer) return <span>{text}</span>;
  return (
    <button
      type="button"
      className="rounded-sm text-left text-primary underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      aria-label={t("explorer.details.reveal", { name: label })}
      onClick={() => explorer.revealFile(fileId)}
    >
      {text}
    </button>
  );
}

function NameList({ children }: { children: ReactNode[] }) {
  return <ul className="flex flex-wrap gap-x-1.5 gap-y-0.5">{children.map((c, i) => <li key={i} className="after:content-[','] last:after:content-none">{c}</li>)}</ul>;
}

/** The drawer's first section, only for design sources. */
function DesignSourceSection({ file, model }: { file: FileOut; model: ModelDetail }) {
  const { t } = useTranslation();
  const { data, isError } = useDesignSource(file.id);
  const canEdit = useCanEditSource(model);
  const [editing, setEditing] = useState(false);
  return (
    <>
      <section aria-label={t("designSource.title")}>
        <div className="mb-2.5 flex h-7 items-center gap-2">
          <TriangleRightIcon className="size-4 text-primary" aria-hidden />
          <h3 className="flex-1 text-sm font-semibold">{t("designSource.title")}</h3>
          {canEdit ? (
            <Button type="button" size="sm" variant="outline" aria-label={t("designSource.editAria", { path: file.rel_path })} onClick={() => setEditing(true)}>
              {t("common.edit")}
            </Button>
          ) : null}
        </div>
        {data ? (
          <DesignSourceDetails source={data} model={model} />
        ) : (
          <p className="text-[13px] text-muted-foreground">{t(isError ? "designSource.loadFailed" : "designSource.loading")}</p>
        )}
      </section>
      <hr className="-mx-3 my-3.5 border-border" />
      {editing ? <DesignSourceDialog file={file} model={model} onClose={() => setEditing(false)} /> : null}
    </>
  );
}

/** The row's details drawer: everything demoted off the one-line row (path, status, hash, full
 * dimensions/volume, printers, embedded settings, tags). */
export function FileDetails({ file, model }: { file: FileOut; model: ModelDetail }) {
  const { t } = useTranslation();
  const meta = fileMetaLine(file);
  const explorer = useExplorerOptional();
  const parts = file.parts ?? [];
  const prints = (file.printed_in ?? []).flatMap((id) => explorer?.files.find((f) => f.id === id) ?? []);
  return (
    <div className="mx-2 mb-2 ml-12 rounded-lg border bg-background/60 p-3" data-testid={`file-details-${file.id}`}>
      {file.design_source_label ? <DesignSourceSection file={file} model={model} /> : null}
      <dl className="grid grid-cols-[repeat(auto-fill,minmax(12rem,1fr))] gap-x-5 gap-y-2.5">
        <Field label={t("explorer.details.path")}>
          <span className="font-mono text-xs">{file.rel_path}</span>
        </Field>
        <Field label={t("explorer.details.status")}>{file.verified_at ? t("explorer.stored") : t(file.waiting_for_storage ? "explorer.waitingForStorage" : "explorer.processing")}</Field>
        <Field label={t("explorer.details.size")}>
          {humanizeBytes(file.size)} · {formatDateTime(file.mtime)}
        </Field>
        <Field label={t("explorer.details.hash")}>
          <CopyableHash hash={file.blob_hash} compact />
        </Field>
        {meta ? (
          <Field label={t("explorer.details.info")} wide>
            {meta}
          </Field>
        ) : null}
        {parts.length ? (
          <Field label={t("explorer.details.contains")} wide>
            <NameList>
              {parts.map((p, i) => (
                <Reveal key={i} label={partLabel(p.name)} fileId={p.file_id} suffix={p.count > 1 ? `×${p.count}` : undefined} />
              ))}
            </NameList>
          </Field>
        ) : null}
        {prints.length ? (
          <Field label={t("explorer.details.printedIn")} wide>
            <NameList>
              {prints.map((p) => (
                <Reveal key={p.id} label={baseName(p.rel_path)} fileId={p.id} />
              ))}
            </NameList>
          </Field>
        ) : null}
        <Field label={t("explorer.details.tags")} wide>
          <EntityTags target={{ kind: "file", modelId: model.id, relPath: file.rel_path }} tags={file.tag_refs} />
        </Field>
        {file.embedded ? (
          <Field label={t("explorer.details.settings")} wide>
            <EmbeddedSettingsSummary embedded={file.embedded} />
          </Field>
        ) : null}
      </dl>
    </div>
  );
}
