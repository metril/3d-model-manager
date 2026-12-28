/** What the whole build costs; what is unknown is named, never counted as zero. */
import { useTranslation } from "react-i18next";

import type { GuideBuild } from "@/api/types";
import { EMPTY_VALUE, formatCost } from "@/lib/format";

export function BuildCostBlock({ build, onShow }: { build: GuideBuild; onShow: (kind: "part" | "item", id: string) => void }) {
  const { t } = useTranslation();
  const { cost } = build;
  const unknown = (kind: "part" | "item") => cost.unpriced.some((u) => u.kind === kind);
  const print = unknown("part") && cost.print === 0 ? null : cost.print;
  const bought = unknown("item") && !build.items.some((i) => i.cost !== null) ? null : cost.bought;
  const known = (build.parts.length > 0 && print !== null) || (build.items.length > 0 && bought !== null);
  const total = cost.complete || known ? cost.total : null;
  const shown = (value: number | null) => (value === null ? EMPTY_VALUE : formatCost(value));
  const rows = [
    ...(build.parts.length ? [[t("guideBuild.cost.print"), shown(print)]] : []),
    ...(build.items.length ? [[t("guideBuild.cost.bought"), shown(bought)]] : []),
  ];

  return (
    <section className="min-w-0 text-sm">
      <h3 className="mb-1 border-b border-border pb-1 font-semibold">{t("guideBuild.cost.title")}</h3>
      <dl className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 px-1 tabular-nums">
        {rows.map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="text-right">{value}</dd>
          </div>
        ))}
        <dt className="truncate font-medium">
          {cost.complete ? t("guideBuild.cost.total") : t("guideBuild.cost.totalWithout", { count: cost.unpriced.length })}
        </dt>
        <dd className="text-right font-medium">{shown(total)}</dd>
      </dl>
      {cost.unpriced.length > 0 && (
        <ul className="mt-1">
          {cost.unpriced.map((u) => (
            <li key={`${u.kind}:${u.id}`} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 px-1">
              <button
                type="button"
                title={u.name}
                onClick={() => onShow(u.kind, u.id)}
                className="min-h-7 truncate rounded-sm text-left text-primary underline outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
              >
                {u.name}
              </button>
              <span className="text-xs text-muted-foreground">{t(`guideBuild.cost.reason.${u.reason}`)}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
