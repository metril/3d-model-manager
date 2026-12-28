/** `/inventory/hardware`: own stock, everyone's, and the shared catalogue. */
import { getRouteApi, useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import type { HardwareOut } from "@/api/types";
import { HardwarePicker } from "@/components/guide-editor/HardwarePicker";
import { AddStockDialog } from "@/components/inventory/hardware/AddStockDialog";
import { CatalogueList } from "@/components/inventory/hardware/CatalogueList";
import { StockList } from "@/components/inventory/hardware/StockList";
import { PageContainer } from "@/components/ui/page-container";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";

const routeApi = getRouteApi("/authenticated/inventory/hardware");
const TABS = ["mine", "all", "catalogue"] as const;

export function HardwarePage() {
  const { t } = useTranslation();
  const { can } = useAuth();
  const navigate = useNavigate();
  const search = routeApi.useSearch();
  const tab = TABS.find((x) => x === search.tab) ?? "mine";
  const [adding, setAdding] = useState<HardwareOut | null>(null);

  return (
    <PageContainer width="default">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold tracking-tight text-foreground">{t("hardwarePage.title")}</h1>
          <p className="text-sm text-muted-foreground">{t("hardwarePage.subtitle")}</p>
        </div>
        {/* Kept in place on the other tabs, so the tabs below do not move. */}
        <div className="flex h-8 items-center">
          {tab === "mine" && can("inventory:write") && <HardwarePicker label={t("hardwarePage.addStock")} onPick={setAdding} />}
        </div>
      </div>
      <Tabs
        value={tab}
        onValueChange={(v) => void navigate({ to: "/inventory/hardware", search: { tab: v === "mine" ? undefined : v } })}
      >
        <TabsList aria-label={t("hardwarePage.title")} className="max-w-full justify-start overflow-x-auto [&>*]:flex-none max-[359px]:[&>*]:px-0.5">
          {TABS.map((x) => (
            <TabsTrigger key={x} value={x}>
              {t(`hardwarePage.tab.${x}`)}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>
      {tab === "catalogue" ? (
        <CatalogueList
          part={search.part}
          search={search}
          onSearch={(patch) => void navigate({ to: "/inventory/hardware", search: (old) => ({ ...old, ...patch }), replace: true })}
        />
      ) : (
        <StockList key={tab} all={tab === "all"} />
      )}
      {adding && <AddStockDialog hardware={adding} onClose={() => setAdding(null)} />}
    </PageContainer>
  );
}
