import { ROW_LINE } from "@/components/ui/row-line";
import { useRef, useState } from "react";
import { PlusIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import { useCatalogue } from "@/api/hardware";
import type { HardwareCategory, HardwareOut } from "@/api/types";
import { NewHardwareDialog } from "@/components/guide-editor/NewHardwareDialog";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useDebouncedValue } from "@/lib/format";
import { failure, brands } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { AddStockDialog } from "./AddStockDialog";
import { EntrySheet } from "./EntrySheet";
import { CategoryFilter, SearchFilter } from "./filters";
import { Heading, LoadMore } from "./shared";

const COLUMNS =
  "grid grid-cols-[minmax(0,1fr)_5rem] items-center gap-x-2 px-3 @3xl:grid-cols-[minmax(0,1fr)_8rem_12rem_5rem_5rem]";
const WIDE = "hidden min-w-0 truncate text-muted-foreground @3xl:block";

export function CatalogueList() {
  const { t } = useTranslation();
  const { can } = useAuth();
  const canWrite = can("inventory:write");
  const [text, setText] = useState("");
  const [category, setCategory] = useState<HardwareCategory>();
  const [openId, setOpenId] = useState<number | null>(null);
  const [adding, setAdding] = useState<HardwareOut | null>(null);
  const [creating, setCreating] = useState(false);
  const [made, setMade] = useState<HardwareOut | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const q = useDebouncedValue(text.trim(), 300);
  const list = useCatalogue(q, category);
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const total = list.data?.pages[0]?.total;
  // A new entry may not be on a loaded page.
  const opened = items.find((i) => i.id === openId) ?? (made?.id === openId ? made : null);

  return (
    <div className="@container flex flex-col gap-3">
      <div className="flex flex-wrap items-end gap-3">
        <SearchFilter value={text} onChange={setText} />
        <CategoryFilter value={category} onChange={setCategory} />
        {canWrite && (
          <Button type="button" variant="outline" className="ml-auto" onClick={() => setCreating(true)}>
            <PlusIcon />
            {t("guideEditor.newEntry")}
          </Button>
        )}
      </div>
      <p role="status" className="h-5 text-sm text-muted-foreground">
        {total === undefined ? "" : t("hardwarePage.parts", { count: total })}
      </p>
      {list.isLoading ? (
        <Skeleton className="h-32 w-full rounded-lg" />
      ) : list.isError && !items.length ? (
        <p role="alert" className="text-destructive">
          {failure(list.error, t("hardwarePage.loadFailed"))}
        </p>
      ) : !items.length ? (
        <p className="py-4 text-center text-muted-foreground">{t("hardwarePage.noMatch")}</p>
      ) : (
        <div role="table" aria-label={t("hardwarePage.tab.catalogue")} className="overflow-hidden rounded-xl border border-border bg-card">
          <Heading className={COLUMNS}>
            <span role="columnheader">{t("hardwarePage.field.part")}</span>
            <span role="columnheader" className={WIDE}>{t("hardwarePage.field.standard")}</span>
            <span role="columnheader" className={WIDE}>{t("hardwarePage.makers")}</span>
            <span role="columnheader" className={cn(WIDE, "text-right")}>{t("hardwarePage.field.mine")}</span>
            <span role="columnheader" />
          </Heading>
          <div>
            {items.map((hw) => (
              <div role="row" key={hw.id} className={cn(COLUMNS, ROW_LINE, "min-h-12 py-1.5")}>
                <span role="cell" className="min-w-0">
                  <button
                    type="button"
                    className="block w-full rounded-sm text-left break-words hover:underline focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none"
                    onClick={(e) => {
                      opener.current = e.currentTarget;
                      setOpenId(hw.id);
                    }}
                  >
                    {hw.name}
                  </button>
                  <span className="block text-xs break-words text-muted-foreground @3xl:hidden">
                    {[hw.standard, brands(hw), (hw.mine ?? 0) > 0 && t("hardwarePage.mine", { count: hw.mine })].filter(Boolean).join(" · ")}
                  </span>
                </span>
                <span role="cell" className={WIDE}>{hw.standard}</span>
                <span role="cell" className={WIDE} title={brands(hw)}>{brands(hw)}</span>
                <span role="cell" className={cn(WIDE, "text-right tabular-nums")}>{hw.mine || ""}</span>
                <span role="cell">
                  {canWrite && (
                    <Button type="button" variant="outline" size="sm" className="w-full" aria-label={t("hardwarePage.stockNamed", { name: hw.name })} onClick={() => setAdding(hw)}>
                      {t("common.add")}
                    </Button>
                  )}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
      <LoadMore more={list.hasNextPage} loading={list.isFetching} failed={list.isError} onMore={() => void list.fetchNextPage()} />
      <EntrySheet opener={opener} hardware={opened} onClose={() => setOpenId(null)} />
      {adding && <AddStockDialog hardware={adding} onClose={() => setAdding(null)} />}
      {creating && (
        <NewHardwareDialog
          onClose={() => setCreating(false)}
          onAdded={(hw) => {
            setMade(hw);
            setOpenId(hw.id);
          }}
        />
      )}
    </div>
  );
}
