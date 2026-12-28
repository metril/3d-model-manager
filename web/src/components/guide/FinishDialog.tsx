/** What finishing takes from one's own stock: the server's suggestion, by
 * maker, to be changed before it is sent. */
import { useState } from "react";
import { useQueries } from "@tanstack/react-query";
import { PlusIcon, XIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { api, ApiError } from "@/api/client";
import type { useBuildActions } from "@/api/guideBuild";
import type { GuideBuild, GuideBuildItem, GuideOutline, HardwareOut, HardwareSource, HardwareStockPage } from "@/api/types";
import { Button } from "@/components/ui/button";
import { DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";
import { ROW_LINE } from "@/components/ui/row-line";
import { Switch } from "@/components/ui/switch";
import { makerName, sizeName, withMaker } from "@/lib/hardware";
import { cn } from "@/lib/utils";

interface Line {
  stock_id: number;
  amount: string;
}
interface Choice {
  stock_id: number;
  maker: string;
  /** `null` until one's stock is read. */
  quantity: number | null;
}

const round = (n: number) => Number(n.toFixed(2));
/** Up to two places, as the server counts a need; float noise aside. */
const roundUp = (n: number) => Math.ceil(Math.round(n * 1e6) / 1e4) / 100;
const number = (text: string) => Number(text.trim().replace(",", ".") || 0);
const suggested = (item: GuideBuildItem): Line[] =>
  item.assigned_stock.map((s) => ({ stock_id: s.stock_id, amount: String(roundUp(s.quantity)) }));

const EXTRAS = ["material", "finish"];
const plain = (value: unknown) => String(value).trim().toLowerCase();
/** The same size, and whatever material and finish the line names. */
function fits(need: HardwareOut, entry: HardwareOut): boolean {
  const a = need.spec as unknown as Record<string, unknown>;
  const b = entry.spec as unknown as Record<string, unknown>;
  return [...new Set([...Object.keys(a), ...Object.keys(b)])].every((key) =>
    EXTRAS.includes(key) && a[key] == null ? true : plain(a[key] ?? "") === plain(b[key] ?? ""),
  );
}

async function ownStock(q: string, signal: AbortSignal) {
  const rows: HardwareStockPage["items"] = [];
  let cursor: string | null = "";
  while (cursor !== null) {
    const params: URLSearchParams = new URLSearchParams({ owner: "me", q, limit: "200", ...(cursor && { cursor }) });
    const page: HardwareStockPage = await api.get<HardwareStockPage>(`/hardware-stock?${params}`, { signal });
    rows.push(...page.items);
    cursor = page.next_cursor;
  }
  return rows;
}

export function FinishDialog({
  guide,
  build,
  finish,
  onClose,
}: {
  guide: GuideOutline;
  build: GuideBuild;
  finish: ReturnType<typeof useBuildActions>["finish"];
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [take, setTake] = useState(true);
  // Only the lines changed here; the others follow the build as it is read again.
  const [edited, setEdited] = useState<Record<string, Line[]>>({});
  const [pin] = useState(() => ({ id: build.id, started_at: build.started_at }));
  const [refusal, setRefusal] = useState<string | null>(null);
  // Finished (or undone) elsewhere: what is shown now is another build.
  const gone = !finish.isPending && (build.started_at !== pin.started_at || (pin.id !== null && build.id !== pin.id));
  const over = gone ? t("guideBuild.finishedElsewhere") : refusal;

  const rows = build.items.flatMap((item) => {
    const entry = guide.items.find((i) => i.id === item.id);
    return item.hardware_id !== null && entry?.hardware ? [{ item, entry, hardware: entry.hardware }] : [];
  });
  const stocks = useQueries({
    queries: rows.map(({ hardware }) => ({
      queryKey: ["hardware-stock", "fit", sizeName(hardware)],
      queryFn: ({ signal }: { signal: AbortSignal }) => ownStock(sizeName(hardware), signal),
    })),
  });

  // Short: the list is a narrow one.
  const label = (source: HardwareSource | null, material: unknown) =>
    [source ? makerName(t, source) : t("guideBuild.notKnown"), material].filter(Boolean).join(", ");

  const shown = rows.map(({ item, entry, hardware }, n) => {
    const choices = new Map<number, Choice>();
    for (const s of item.assigned_stock) {
      const maker = label(s.source, s.material);
      choices.set(s.stock_id, { stock_id: s.stock_id, maker, quantity: null });
    }
    for (const row of stocks[n]?.data ?? []) {
      if (!fits(hardware, row.hardware)) continue;
      const material = row.hardware.spec.material;
      for (const part of row.parts) {
        const maker = label(part.source, material);
        if (part.quantity > 0 || choices.has(part.id)) choices.set(part.id, { stock_id: part.id, maker, quantity: part.quantity });
      }
    }
    return {
      item,
      name: withMaker(entry.name ?? hardware.name, item.source),
      choices: [...choices.values()],
      lines: edited[item.id] ?? suggested(item),
    };
  });

  const asked = new Map<number, number>();
  for (const row of shown) {
    for (const line of row.lines) asked.set(line.stock_id, (asked.get(line.stock_id) ?? 0) + (number(line.amount) || 0));
  }
  const wrong = (row: (typeof shown)[number], line: Line) => {
    const n = number(line.amount);
    if (!Number.isFinite(n) || n < 0 || round(n) !== n) return t("guideBuild.badAmount");
    const there = row.choices.find((c) => c.stock_id === line.stock_id)?.quantity ?? null;
    return there !== null && (asked.get(line.stock_id) ?? 0) > there ? t("guideBuild.onlyThere", { n: there }) : null;
  };
  const invalid = take && shown.some((row) => row.lines.some((line) => wrong(row, line)));

  function send() {
    finish.send(
      pin,
      (now) =>
        !take
          ? []
          : now.items.flatMap((item) =>
              (edited[item.id] ?? suggested(item))
                .filter((line) => number(line.amount) > 0)
                .map((line) => ({ item_id: item.id, stock_id: line.stock_id, quantity: number(line.amount) })),
            ),
      {
        onSuccess: onClose,
        onError: (error) => {
          const code = error instanceof ApiError ? error.code : undefined;
          if (code === "build_changed") setRefusal(t("guideBuild.changedElsewhere"));
          else if (code === "empty_build") setRefusal(t("guideBuild.finishedElsewhere"));
          // Short since it was read: stays open, with what is there now marked.
          else if (code !== "not_enough") onClose();
        },
      },
    );
  }

  if (over) {
    return (
      <FormDialog open onOpenChange={(open) => !open && onClose()} dirty={false} className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{t("guideBuild.finishTitle")}</DialogTitle>
          <DialogDescription role="alert">{over}</DialogDescription>
        </DialogHeader>
        <DialogFooter showCloseButton />
      </FormDialog>
    );
  }

  return (
    <FormDialog open onOpenChange={(open) => !open && onClose()} dirty={Object.keys(edited).length > 0} busy={finish.isPending} className="sm:max-w-md">
      <form
        className="grid min-w-0 gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          e.stopPropagation();
          if (!invalid) send();
        }}
      >
        <DialogHeader>
          <DialogTitle>{t("guideBuild.finishTitle")}</DialogTitle>
          <DialogDescription>
            {t("guideBuild.copiesLine", { count: build.copies })} {t("guideBuild.finishBody")}
          </DialogDescription>
        </DialogHeader>
        {shown.length === 0 ? (
          <p className="text-muted-foreground">{t("guideBuild.nothingTaken")}</p>
        ) : (
          <>
            <div className="flex h-8 items-center gap-2">
              <Label htmlFor="finish-take">{t("guideBuild.takeStock")}</Label>
              <Switch id="finish-take" checked={take} onCheckedChange={setTake} />
            </div>
            <ul className="max-h-[50svh] min-w-0 overflow-x-hidden overflow-y-auto border-y border-border">
              {shown.map((row) => {
                const { item, lines, choices, name } = row;
                const taken = round(lines.reduce((sum, l) => sum + (number(l.amount) || 0), 0));
                const short = take && !item.ticked && taken < item.needed;
                const unused = choices.filter((c) => (c.quantity ?? 0) > 0 && !lines.some((l) => l.stock_id === c.stock_id));
                const change = (next: Line[]) => setEdited((e) => ({ ...e, [item.id]: next }));
                return (
                  <li key={item.id} className={cn(ROW_LINE, "flex flex-col gap-1.5 px-0.5 py-2")}>
                    <div className="flex items-baseline justify-between gap-2">
                      <span className="min-w-0 font-medium break-words">{name}</span>
                      <span className="shrink-0 text-muted-foreground tabular-nums">{t("guideBuild.need", { n: item.needed })}</span>
                    </div>
                    {lines.map((line, at) => {
                      const choice = choices.find((c) => c.stock_id === line.stock_id);
                      const problem = take ? wrong(row, line) : null;
                      const set = (next: Partial<Line>) => change(lines.map((l, i) => (i === at ? { ...l, ...next } : l)));
                      return (
                        <div key={line.stock_id} className="min-w-0 space-y-0.5">
                          <div className="flex items-center gap-2">
                            <select
                              aria-label={t("guideBuild.makerFor", { name })}
                              className={cn(nativeSelectClass, "min-w-0 flex-1")}
                              disabled={!take}
                              value={line.stock_id}
                              onChange={(e) => set({ stock_id: Number(e.target.value) })}
                            >
                              {choices.map((c) => (
                                <option key={c.stock_id} value={c.stock_id} disabled={c.stock_id !== line.stock_id && lines.some((l) => l.stock_id === c.stock_id)}>
                                  {c.quantity === null ? c.maker : `${c.maker} (${c.quantity})`}
                                </option>
                              ))}
                            </select>
                            <Input
                              aria-label={t("guideBuild.amountFor", { name, maker: choice?.maker ?? "" })}
                              aria-invalid={problem ? true : undefined}
                              inputMode="decimal"
                              className="w-[110px] text-right tabular-nums"
                              disabled={!take}
                              value={line.amount}
                              onChange={(e) => set({ amount: e.target.value })}
                            />
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon"
                              disabled={!take}
                              aria-label={t("guideBuild.removeLine", { name, maker: choice?.maker ?? "" })}
                              onClick={() => change(lines.filter((_, i) => i !== at))}
                            >
                              <XIcon />
                            </Button>
                          </div>
                          {problem && <p className="text-right text-xs text-destructive">{problem}</p>}
                        </div>
                      );
                    })}
                    <div className="flex min-h-6 items-center justify-between gap-2">
                      <span className="text-xs">
                        {short && (choices.length === 0 ? `${t("guideBuild.noStock")} · ` : "")}
                        {short && t("guideBuild.short", { n: round(item.needed - taken) })}
                      </span>
                      {unused.length > 0 && (
                        <Button type="button" variant="ghost" size="xs" disabled={!take} onClick={() => change([...lines, { stock_id: unused[0]!.stock_id, amount: "" }])}>
                          <PlusIcon />
                          {t("guideBuild.addLine")}
                        </Button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          </>
        )}
        {invalid && (
          <p role="alert" className="text-destructive">
            {t("guideBuild.fixAmounts")}
          </p>
        )}
        <DialogFooter showCloseButton closeLabel={t("common.cancel")}>
          <Button type="submit" disabled={invalid || finish.isPending} title={invalid ? t("guideBuild.fixAmounts") : undefined}>
            {t("guideBuild.finish")}
          </Button>
        </DialogFooter>
      </form>
    </FormDialog>
  );
}
