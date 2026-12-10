import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { CopyableHash } from "@/components/model-detail/CopyableHash";
import { EmbeddedSettingsSummary } from "@/components/model-detail/EmbeddedSettingsSummary";
import { fileMetaLine } from "@/components/model-detail/explorer/fileMeta";
import { EntityTags } from "@/components/tags/EntityTags";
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

/** The row's details drawer: everything demoted off the one-line row (path, status, hash, full
 * dimensions/volume, printers, embedded settings, tags). */
export function FileDetails({ file, model }: { file: FileOut; model: ModelDetail }) {
  const { t } = useTranslation();
  const meta = fileMetaLine(file);
  return (
    <div className="mx-2 mb-2 ml-12 rounded-lg border bg-background/60 p-3" data-testid={`file-details-${file.id}`}>
      <dl className="grid grid-cols-[repeat(auto-fill,minmax(12rem,1fr))] gap-x-5 gap-y-2.5">
        <Field label={t("explorer.details.path")}>
          <span className="font-mono text-xs">{file.rel_path}</span>
        </Field>
        <Field label={t("explorer.details.status")}>{file.verified_at ? t("explorer.stored") : t("explorer.processing")}</Field>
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
