import { useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { useDeleteStock, usePatchStock } from "@/api/hardwareStock";
import { useLocations } from "@/api/spoolAdmin";
import type { HardwareStockOut, HardwareStockPart, HardwareStockPatchIn } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { COMPACT, Row } from "@/components/guide-editor/fields";
import { Button } from "@/components/ui/button";
import { nativeSelectClass } from "@/components/ui/native-select";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { formatCost, formatDateTime } from "@/lib/format";
import { failure, makerName } from "@/lib/hardware";
import { readOnlyText } from "@/lib/permissions";
import { cn } from "@/lib/utils";
import { AddStockDialog } from "./AddStockDialog";
import { Amount, SavedInput } from "./shared";

function Part({ row, part }: { row: HardwareStockOut; part: HardwareStockPart }) {
  const { t } = useTranslation();
  const patch = usePatchStock(part.id);
  const remove = useDeleteStock();
  const { data: user } = useAuth();
  const locations = useLocations();
  const [asking, setAsking] = useState(false);
  const [refused, setRefused] = useState(0);
  const maker = makerName(t, part.source);
  const label = (key: string) => t(`hardwarePage.field.${key}`);
  const id = (key: string) => `stock-${part.id}-${key}`;
  const save = (body: HardwareStockPatchIn) =>
    patch.mutate(body, {
      onError: (error) => {
        setRefused((n) => n + 1);
        toast.error(failure(error, t("hardwarePage.saveFailed")));
      },
    });

  return (
    <section aria-label={maker} className="flex flex-col gap-2 border-t border-border pt-3">
      <h3 className="font-semibold break-words">{maker}</h3>
      {row.can_edit ? (
        <>
          <Row label={label("amount")}>
            <Amount part={part} name={row.hardware.name} />
          </Row>
          <Row label={label("price")} htmlFor={id("price")}>
            <SavedInput
              key={refused}
              id={id("price")}
              inputMode="decimal"
              className={cn("text-right tabular-nums", COMPACT)}
              value={part.unit_cost === null ? "" : String(part.unit_cost)}
              onSave={(text) => {
                const n = text.trim() ? Number(text.replace(",", ".")) : null;
                if (n === null || n >= 0) save({ unit_cost: n });
                else {
                  setRefused((x) => x + 1);
                  toast.error(t("hardwarePage.badPrice"));
                }
              }}
            />
          </Row>
          <Row label={label("location")} htmlFor={id("location")}>
            <select
              id={id("location")}
              className={cn(nativeSelectClass, "w-full min-w-0")}
              value={part.location?.id ?? ""}
              onChange={(e) => save({ location_id: e.target.value ? Number(e.target.value) : null })}
            >
              <option value="">–</option>
              {(locations.data ?? []).map((l) => (
                <option key={l.id} value={l.id}>
                  {l.name}
                </option>
              ))}
            </select>
          </Row>
          <Row label={label("notes")} htmlFor={id("notes")}>
            <SavedInput id={id("notes")} maxLength={500} value={part.notes ?? ""} onSave={(text) => save({ notes: text.trim() || null })} />
          </Row>
        </>
      ) : (
        <dl className="grid grid-cols-[5rem_minmax(0,1fr)] gap-x-2 gap-y-1">
          {(
            [
              ["amount", String(part.quantity)],
              ["price", part.unit_cost === null ? "–" : formatCost(part.unit_cost)],
              ["location", part.location?.name ?? "–"],
              ["notes", part.notes ?? "–"],
            ] as const
          ).map(([key, value]) => (
            <div key={key} className="contents">
              <dt className="text-muted-foreground">{label(key)}</dt>
              <dd className="break-words tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
      )}
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs text-muted-foreground">{t("hardwarePage.updatedAt", { date: formatDateTime(part.updated_at) })}</span>
        {row.can_edit && (
          <Button type="button" variant="ghost" size="sm" aria-label={t("hardwarePage.removeNamed", { name: maker })} onClick={() => setAsking(true)}>
            {t("common.remove")}
          </Button>
        )}
      </div>
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={t("hardwarePage.removeTitle", { name: maker })}
        description={
          row.owner.id === user?.id
            ? t("hardwarePage.removeBody", { count: part.quantity })
            : t("hardwarePage.removeBodyOf", { count: part.quantity, name: row.owner.name })
        }
        confirmLabel={t("common.remove")}
        cancelLabel={t("common.cancel")}
        destructive
        onConfirm={() => remove.mutate(part.id, { onError: (e) => toast.error(failure(e, t("hardwarePage.saveFailed"))) })}
      />
    </section>
  );
}

export function StockSheet({
  row,
  onClose,
  opener,
}: {
  row: HardwareStockOut | null;
  onClose: () => void;
  /** What opened it, to give the focus back to. */
  opener: RefObject<HTMLElement | null>;
}) {
  const { t } = useTranslation();
  const { can, data: user } = useAuth();
  const [adding, setAdding] = useState(false);
  // Adding goes to one's own stock, so not from another person's row.
  const mine = row && row.owner.id === user?.id && can("inventory:write");
  return (
    <>
      <Sheet open={row !== null && !adding} onOpenChange={(open) => !open && onClose()}>
        <SheetContent
          side="right"
          className="sm:max-w-lg"
          onCloseAutoFocus={(event) => {
            // Not while only stepping aside for a form.
            if (row !== null || !opener.current?.isConnected) return;
            event.preventDefault();
            opener.current.focus();
          }}
        >
          {row && (
            <>
              <SheetHeader>
                <SheetTitle className="break-words">{row.hardware.name}</SheetTitle>
                <SheetDescription>
                  {[
                    row.hardware.standard,
                    // With a place chosen the parts listed are that place's only.
                    row.total_everywhere !== row.total && t("hardwarePage.here", { count: row.total }),
                    t("hardwarePage.total", { count: row.total_everywhere }),
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </SheetDescription>
              </SheetHeader>
              <div className="flex flex-col gap-4 overflow-y-auto px-4 pb-4">
                {!row.can_edit && <p className="text-muted-foreground">{readOnlyText(t, row.owner.name)}</p>}
                {mine && (
                  <Button type="button" variant="outline" onClick={() => setAdding(true)}>
                    {t("hardwarePage.addStock")}
                  </Button>
                )}
                {row.parts.map((part) => (
                  <Part key={part.id} row={row} part={part} />
                ))}
              </div>
            </>
          )}
        </SheetContent>
      </Sheet>
      {adding && row && <AddStockDialog hardware={row.hardware} onClose={() => setAdding(false)} />}
    </>
  );
}
