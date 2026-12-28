/** The parts lists on paper, with a box to tick by hand. */
import { withMaker } from "@/lib/hardware";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import type { GuideOutline } from "@/api/types";

interface Row {
  id: string;
  name: string;
  detail: ReactNode;
  quantity?: string;
}

function Table({ title, heading, quantity, rows }: { title: string; heading: string; quantity: string; rows: Row[] }) {
  if (rows.length === 0) return null;
  return (
    <table className="w-full table-fixed border-collapse text-sm">
      <colgroup>
        <col className="w-8" />
        <col />
        <col className="w-20" />
      </colgroup>
      {/* The heading rows repeat on every page. */}
      <thead>
        <tr>
          <th colSpan={3} className="pt-2 pb-1 text-left text-base font-semibold">
            {title}
          </th>
        </tr>
        <tr className="border-b border-border text-xs text-muted-foreground">
          <th />
          <th className="py-1 text-left font-medium">{heading}</th>
          <th className="py-1 text-right font-medium">{quantity}</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.id} className="break-inside-avoid border-b border-border align-top">
            <td className="py-1.5">
              <span aria-hidden className="mt-0.5 block size-3.5 rounded-xs border border-foreground" />
            </td>
            <td className="py-1.5 break-words">
              {row.name}
              {row.detail && <span className="block text-xs text-muted-foreground">{row.detail}</span>}
            </td>
            <td className="py-1.5 text-right tabular-nums">{row.quantity}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function PrintParts({ guide }: { guide: GuideOutline }) {
  const { t } = useTranslation();
  return (
    <section className="space-y-3">
      <Table
        title={t("guidePage.printed")}
        heading={t("guidePage.part")}
        quantity={t("guidePage.qty")}
        rows={guide.parts.map((p) => ({
          id: p.id,
          name: p.name,
          detail: [p.material, p.color, p.print_notes].filter(Boolean).join(" · "),
          quantity: String(p.quantity),
        }))}
      />
      <Table
        title={t("guidePage.bought")}
        heading={t("guidePage.item")}
        quantity={t("guidePage.qty")}
        rows={guide.items.map((i) => ({
          id: i.id,
          name: withMaker(i.name, i.source),
          detail: [i.details, i.notes, i.url].filter(Boolean).join(" · "),
          quantity: `${i.quantity}${i.unit ? ` ${i.unit}` : ""}`,
        }))}
      />
      <Table
        title={t("guidePage.tools")}
        heading={t("guidePage.tool")}
        quantity=""
        rows={guide.tools.map((tool) => ({ id: tool.id, name: tool.name, detail: tool.used_for }))}
      />
    </section>
  );
}
