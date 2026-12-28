/** What is being imported, with its licence and source: seen before anything is taken. */
import type { Ref } from "react";
import { useTranslation } from "react-i18next";

import type { HardwareImport } from "@/api/types";
import { packTitle } from "./review";

/** Only web addresses become links: a pack's text is not trusted. */
const web = (path: string | undefined) => (path && /^https?:\/\//i.test(path) ? path : undefined);

function Named({ items }: { items: { name?: string; title?: string; path?: string }[] }) {
  return items.map((item, i) => {
    const text = item.title || item.name || item.path;
    return (
      <span key={i}>
        {i > 0 && ", "}
        {web(item.path) ? (
          <a className="underline underline-offset-2" href={web(item.path)} target="_blank" rel="noreferrer">
            {text}
          </a>
        ) : (
          text
        )}
      </span>
    );
  });
}

/** `ref`: where the focus goes on a new step. */
export function PackHead({ row, ref }: { row: HardwareImport; ref?: Ref<HTMLDivElement> }) {
  const { t } = useTranslation();
  const licenses = (row.pack?.licenses ?? []).filter(Boolean);
  const sources = ((row.pack?.sources ?? []) as { title?: string; path?: string }[]).filter(Boolean);
  const home = web(row.pack?.homepage);
  return (
    <div ref={ref} tabIndex={-1} className="min-w-0 rounded-sm text-sm outline-none focus-visible:ring-3 focus-visible:ring-ring/50">
      <p className="font-medium break-words">
        {packTitle(row)}
        {row.pack?.version && <span className="font-normal text-muted-foreground"> {row.pack.version}</span>}
      </p>
      <p className="break-words text-muted-foreground">
        {t("hardwareImport.licence")}: {licenses.length ? <Named items={licenses} /> : t("hardwareImport.noLicence")}
        {(sources.length > 0 || home) && (
          <>
            {" · "}
            {t("hardwareImport.source")}: <Named items={sources.length ? sources : [{ path: home }]} />
          </>
        )}
      </p>
    </div>
  );
}
