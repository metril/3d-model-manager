import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { useLinkParts, type DesignSource, type SourceValue } from "@/api/designSources";
import type { ModelDetail } from "@/api/types";
import { useExplorerOptional } from "@/components/model-detail/explorer/explorerContext";

function Field({ label, children, wide }: { label: string; children: ReactNode; wide?: boolean }) {
  return (
    <div className={wide ? "col-span-full min-w-0" : "min-w-0"}>
      <dt className="text-[11px] tracking-wide text-muted-foreground uppercase">{label}</dt>
      <dd className="mt-0.5 min-w-0 text-[13px] [overflow-wrap:anywhere]">{children}</dd>
    </div>
  );
}

function Pairs({ values }: { values: Record<string, SourceValue> }) {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-0.5">
      {Object.entries(values).map(([name, value]) => (
        <li key={name}>
          <span className="font-mono text-xs">{name}</span> {String(value)}
        </li>
      ))}
    </ul>
  );
}

/** The read-only view of a file's design source, in the row drawer and the viewers' dialog. */
export function DesignSourceDetails({ source, model }: { source: DesignSource; model: ModelDetail }) {
  const { t } = useTranslation();
  const explorer = useExplorerOptional();
  const files = model.current_revision?.files ?? [];
  const linked = source.links.map((link) => ({ ...link, file: files.find((f) => f.rel_path === link.path) }));
  const parts = useLinkParts(linked.flatMap((l) => (l.part && l.file ? [{ hash: l.file.blob_hash, format: l.file.format }] : [])));
  const tool = [source.tool, source.tool_version].filter(Boolean).join(" ");
  return (
    <dl className="grid grid-cols-[repeat(auto-fill,minmax(12rem,1fr))] gap-x-5 gap-y-2.5">
      {tool ? <Field label={t("designSource.tool")}>{tool}</Field> : null}
      {source.design_name ? <Field label={t("designSource.designName")}>{source.design_name}</Field> : null}
      {source.units ? <Field label={t("designSource.units")}>{source.units}</Field> : null}
      {source.url ? (
        <Field label={t("designSource.link")} wide>
          <a href={source.url} target="_blank" rel="noopener noreferrer" className="rounded-sm text-primary underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
            {source.url}
          </a>
        </Field>
      ) : null}
      {Object.keys(source.parameters).length ? (
        <Field label={t("designSource.parameters")} wide>
          <Pairs values={source.parameters} />
        </Field>
      ) : null}
      {linked.length ? (
        <Field label={t("designSource.links")} wide>
          <ul className="flex flex-wrap gap-x-4 gap-y-0.5">
            {linked.map(({ path, part, file }) => {
              const name = part && file ? (parts.get(file.blob_hash)?.find((p) => p.key === part)?.name ?? part) : part;
              const text = name ? `${path}: ${name}` : path;
              return (
                <li key={`${path}#${part ?? ""}`}>
                  {file && explorer ? (
                    <button
                      type="button"
                      className="rounded-sm text-left text-primary underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                      aria-label={t("explorer.details.reveal", { name: text })}
                      onClick={() => explorer.revealFile(file.id)}
                    >
                      {text}
                    </button>
                  ) : (
                    text
                  )}
                </li>
              );
            })}
          </ul>
        </Field>
      ) : null}
      {source.notes ? (
        <Field label={t("designSource.notes")} wide>
          <span className="whitespace-pre-wrap">{source.notes}</span>
        </Field>
      ) : null}
      {Object.keys(source.extra).length ? (
        <Field label={t("designSource.other")} wide>
          <Pairs values={source.extra} />
        </Field>
      ) : null}
    </dl>
  );
}
