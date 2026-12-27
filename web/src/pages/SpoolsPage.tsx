/**
 * `/inventory/spools` (P5 Task 9), replacing the P5 placeholder: the spool
 * inventory table, an "Add spool" action (gated on `inventory:write`), a
 * detail `Sheet` (edit form + usage history) opened by a row click, and a
 * "Materials" link back to `/inventory/materials` (materials themselves
 * stayed there, P3). `?low=1` lands with the table's Low stock filter
 * already on, e.g. from a dashboard low-stock badge (Task 10).
 */
import { getRouteApi, Link, useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import type { SpoolOut } from "@/api/types";
import { ForecastPanel } from "@/components/inventory/ForecastPanel";
import { SpoolForm } from "@/components/inventory/SpoolForm";
import { ColorCatalogPanel } from "@/components/inventory/admin/ColorCatalogPanel";
import { LocationsPanel } from "@/components/inventory/admin/LocationsPanel";
import { SuppliersPanel } from "@/components/inventory/admin/SuppliersPanel";
import { SpoolTable } from "@/components/inventory/SpoolTable";
import { driedDetail } from "@/lib/spoolDried";
import { formatDateTime } from "@/lib/format";
import { canEditItem, readOnlyText } from "@/lib/permissions";
import { SpoolmanLink } from "@/components/inventory/SpoolmanLink";
import { SpoolUsageHistory } from "@/components/inventory/SpoolUsageHistory";
import { useSpool } from "@/api/spools";
import { Button } from "@/components/ui/button";
import { PageContainer } from "@/components/ui/page-container";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";

const routeApi = getRouteApi("/authenticated/inventory/spools");

function SpoolDetailSheet({
  spoolId,
  onOpenChange,
  onCopy,
}: {
  spoolId: number | null;
  onOpenChange: (open: boolean) => void;
  onCopy: (spool: SpoolOut) => void;
}) {
  const { t } = useTranslation();
  const spool = useSpool(spoolId);
  const [editing, setEditing] = useState(false);
  const { can } = useAuth();

  return (
    <>
      {/* The edit pane sits below a Sheet, so the Sheet steps aside while it's open. */}
      <Sheet open={spoolId != null && !editing} onOpenChange={onOpenChange}>
        <SheetContent side="right" className="sm:max-w-lg">
          <SheetHeader>
            <SheetTitle>
              {spool.data ? `${spool.data.material_type}${spool.data.color_name ? ` · ${spool.data.color_name}` : ""}` : t("spoolsPage.spool")}
            </SheetTitle>
            <SheetDescription>{spool.data?.brand ?? t("spoolsPage.details")}</SheetDescription>
          </SheetHeader>
          <div className="flex flex-col gap-4 overflow-y-auto px-4 pb-4">
            {spool.isLoading || !spool.data ? (
              <Skeleton className="h-32 w-full rounded-lg" />
            ) : (
              <>
                {canEditItem(spool.data) ? (
                  <Button type="button" size="sm" variant="outline" onClick={() => setEditing(true)}>
                    {t("common.edit")}
                  </Button>
                ) : (
                  <div className="flex flex-col gap-2">
                    <p className="text-sm text-muted-foreground">
                      {readOnlyText(t, spool.data.created_by_username)}
                    </p>
                    <div className="flex gap-2">
                      <Button type="button" size="sm" variant="outline" className="flex-1" onClick={() => setEditing(true)}>
                        {t("ownership.view")}
                      </Button>
                      {can("inventory:write") ? (
                        <Button type="button" size="sm" variant="outline" className="flex-1" onClick={() => onCopy(spool.data!)}>
                          {t("ownership.makeCopy")}
                        </Button>
                      ) : null}
                    </div>
                  </div>
                )}
                <p className="text-sm text-muted-foreground">
                  {t("spoolsPage.lastDried", { date: formatDateTime(spool.data.last_dried_at) })}
                  {driedDetail(spool.data) ? ` (${driedDetail(spool.data)})` : ""}
                </p>
                <SpoolmanLink spool={spool.data} />
                <SpoolUsageHistory spool={spool.data} />
              </>
            )}
          </div>
        </SheetContent>
      </Sheet>
      {spool.data ? <SpoolForm open={editing} onOpenChange={setEditing} spool={spool.data} /> : null}
    </>
  );
}

const TABS = ["spools", "forecast", "suppliers", "locations", "colors"] as const;
export type SpoolsTab = (typeof TABS)[number];

export function SpoolsPage() {
  const { low, tab: tabParam, spool: spoolParam } = routeApi.useSearch();
  const navigate = useNavigate();
  const { t } = useTranslation();
  const tab: SpoolsTab = TABS.find((x) => x === tabParam) ?? "spools";
  const { can } = useAuth();
  const [openId, setOpenId] = useState<number | null>(spoolParam ? Number(spoolParam) : null);
  const [addOpen, setAddOpen] = useState(false);
  const [copying, setCopying] = useState<SpoolOut | undefined>();
  const [copyOpen, setCopyOpen] = useState(false);

  return (
    <PageContainer width="default">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold tracking-tight text-foreground">{t("spoolsPage.title")}</h1>
          <p className="text-sm text-muted-foreground">{t("spoolsPage.subtitle")}</p>
        </div>
        <div className="flex items-center gap-2">
          <Link to="/inventory/materials" className="text-sm text-primary underline-offset-4 hover:underline">
            {t("spoolsPage.materials")}
          </Link>
          {tab === "spools" && can("inventory:write") ? (
            <Button type="button" onClick={() => setAddOpen(true)}>
              {t("spoolsPage.add")}
            </Button>
          ) : null}
        </div>
      </div>

      <Tabs
        value={tab}
        onValueChange={(v) => void navigate({ to: "/inventory/spools", search: (prev) => ({ ...prev, tab: v === "spools" ? undefined : v }) })}
      >
        <TabsList aria-label={t("spoolAdmin.tabs.label")} className="max-w-full justify-start overflow-x-auto [&>*]:flex-none">
          {TABS.map((x) => (
            <TabsTrigger key={x} value={x}>
              {t(`spoolAdmin.tabs.${x}`)}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      {tab === "spools" ? (
        <SpoolTable onOpen={(spool: SpoolOut) => setOpenId(spool.id)} initialLowStock={low === "1"} />
      ) : tab === "forecast" ? (
        <ForecastPanel />
      ) : tab === "suppliers" ? (
        <SuppliersPanel />
      ) : tab === "locations" ? (
        <LocationsPanel />
      ) : (
        <ColorCatalogPanel />
      )}

      <SpoolDetailSheet
        spoolId={openId}
        onOpenChange={(open) => !open && setOpenId(null)}
        onCopy={(spool) => {
          setOpenId(null);
          setCopying(spool);
          setCopyOpen(true);
        }}
      />
      <SpoolForm open={copyOpen} onOpenChange={setCopyOpen} copyOf={copying} onSaved={(s) => setOpenId(s.id)} />
      <SpoolForm open={addOpen} onOpenChange={setAddOpen} />
    </PageContainer>
  );
}
