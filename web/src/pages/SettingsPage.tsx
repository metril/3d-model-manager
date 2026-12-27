import { DryingSettingsCard } from "@/components/settings/DryingSettingsCard";
import { ScheduledDryingsList } from "@/components/drying/ScheduledDryingsList";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { SearchIcon } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";

import { useAuth } from "@/api/auth";
import { ApiError } from "@/api/client";
import { useStorageBackends } from "@/api/settings";
import { Trans, useTranslation } from "react-i18next";
import { AppearanceCard } from "@/components/settings/AppearanceCard";
import { AutomationCard } from "@/components/settings/AutomationCard";
import { MakerWorldProfilesCard } from "@/components/settings/MakerWorldProfilesCard";
import { BambuAccountCard } from "@/components/settings/BambuAccountCard";
import { TrashRetentionCard } from "@/components/settings/TrashRetentionCard";
import { ArchivePurgeCard } from "@/components/settings/ArchivePurgeCard";
import { LeftoverBlobsCard } from "@/components/settings/LeftoverBlobsCard";
import { ConfirmOutcomeCard } from "@/components/settings/ConfirmOutcomeCard";
import { BackupsCard } from "@/components/settings/BackupsCard";
import { UpdatesCard } from "@/components/settings/UpdatesCard";
import { ApiKeysCard } from "@/components/settings/ApiKeysCard";
import { ConnectionsCard } from "@/components/settings/ConnectionsCard";
import { McpSignInCard } from "@/components/settings/McpSignInCard";
import { ApiReferenceCard } from "@/components/settings/ApiReferenceCard";
import { BrowserExtensionCard } from "@/components/settings/BrowserExtensionCard";
import { CategoriesSection } from "@/components/settings/CategoriesSection";
import { TagManager } from "@/components/settings/tags/TagManager";
import { ChangePasswordCard } from "@/components/settings/ChangePasswordCard";
import { FailureDetectionCard } from "@/components/settings/FailureDetectionCard";
import { ExternalLinksCard } from "@/components/settings/ExternalLinksCard";
import { GroupsCard } from "@/components/settings/GroupsCard";
import { HomeAssistantCard } from "@/components/settings/HomeAssistantCard";
import { EmailPrefsCard } from "@/components/settings/EmailPrefsCard";
import { NotificationsPanel } from "@/components/settings/notifications";
import { OidcProvidersCard } from "@/components/settings/OidcProvidersCard";
import { VirtualPrinterCard } from "@/components/settings/VirtualPrinterCard";
import { PrinterEnabledCard } from "@/components/settings/PrinterEnabledCard";
import { QueueBehaviourCard } from "@/components/settings/QueueBehaviourCard";
import { QueuePreheatCard } from "@/components/settings/QueuePreheatCard";
import { PrinterSetupCard } from "@/components/settings/PrinterSetupCard";
import { PrintablesAccountCard } from "@/components/settings/PrintablesAccountCard";
import { PrintCostCard } from "@/components/settings/PrintCostCard";
import { SchedulesCard } from "@/components/settings/schedules/SchedulesCard";
import { ScanReport } from "@/components/settings/ScanReport";
import { SettingsFormProvider, SettingsSection } from "@/components/settings/settingsForm";
import { useSettingsFormState } from "@/components/settings/useSettingsForm";
import { SiteTokensCard } from "@/components/settings/SiteTokensCard";
import { SlicerIntegrationCard } from "@/components/settings/SlicerIntegrationCard";
import { SpoolmanCard } from "@/components/settings/SpoolmanCard";
import { StorageBackendsCard } from "@/components/settings/StorageBackendsCard";
import { ServerTab } from "@/components/settings/server/ServerTab";
import { SecurityCard } from "@/components/settings/SecurityCard";
import { TwoFactorCard } from "@/components/settings/TwoFactorCard";
import { UsersCard } from "@/components/settings/UsersCard";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { PageContainer } from "@/components/ui/page-container";
import { SaveBar } from "@/components/ui/save-bar";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

const CARD_SELECTOR = '[data-slot="card"],[data-slot="settings-card"]';

/**
 * Filters the cards (and, inside `SettingsCard`s, the rows) under `root` to those matching
 * `query`. Hidden elements carry `data-search-hidden` (see index.css); a section with no
 * visible card hides too. Re-applies when async cards mount.
 */
function useSettingsSearch(root: RefObject<HTMLElement | null>, query: string) {
  useEffect(() => {
    const el = root.current;
    if (!el) return;
    const needle = query.trim().toLowerCase();
    const apply = () => {
      const cards = [...el.querySelectorAll<HTMLElement>(CARD_SELECTOR)].filter((c) => !c.parentElement?.closest(CARD_SELECTOR));
      for (const card of cards) {
        const rows = [...card.querySelectorAll<HTMLElement>('[data-slot="settings-row"]')];
        rows.forEach((r) => r.removeAttribute("data-search-hidden"));
        if (!needle) {
          card.removeAttribute("data-search-hidden");
          continue;
        }
        const title = (card.querySelector('[data-slot="card-title"], h3')?.textContent ?? "").toLowerCase();
        let show = title.includes(needle);
        if (!show && rows.length > 0) {
          for (const r of rows) {
            const hit = (r.textContent ?? "").toLowerCase().includes(needle);
            if (!hit) r.setAttribute("data-search-hidden", "true");
            else show = true;
          }
        }
        if (!show) {
          rows.forEach((r) => r.removeAttribute("data-search-hidden"));
          show = (card.textContent ?? "").toLowerCase().includes(needle);
        }
        if (show) card.removeAttribute("data-search-hidden");
        else card.setAttribute("data-search-hidden", "true");
      }
      for (const sec of el.querySelectorAll<HTMLElement>("[data-settings-section]")) {
        const any = [...sec.querySelectorAll<HTMLElement>(CARD_SELECTOR)].some((c) => !c.closest("[data-search-hidden]"));
        if (!needle || any) sec.removeAttribute("data-search-hidden");
        else sec.setAttribute("data-search-hidden", "true");
      }
    };
    apply();
    let frame = 0;
    const observer = new MutationObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(apply);
    });
    observer.observe(el, { childList: true, subtree: true });
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
    };
  }, [root, query]);
}

interface SectionDef {
  id: string;
  visible: boolean;
  body: ReactNode;
}

function SettingsBody({ sections }: { sections: SectionDef[] }) {
  const { t } = useTranslation();
  const search = useSearch({ strict: false }) as { tab?: string };
  const navigate = useNavigate();
  const form = useSettingsFormState();
  const visibleSections = sections.filter((s) => s.visible);
  const requested = search.tab ?? "general";
  // A click wins locally at once; a changed URL (deep link) takes over again.
  const [lastRequested, setLastRequested] = useState(requested);
  const [picked, setPicked] = useState<string | null>(null);
  if (requested !== lastRequested) {
    setLastRequested(requested);
    setPicked(null);
  }
  const wanted = picked ?? requested;
  const active = visibleSections.some((s) => s.id === wanted) ? wanted : "general";
  const [query, setQuery] = useState("");
  const searching = query.trim() !== "";
  // Sections stay mounted once opened, so unsaved edits survive switching sections.
  const [visited, setVisited] = useState<ReadonlySet<string>>(new Set([active]));
  if (!visited.has(active)) setVisited(new Set([...visited, active]));
  const contentRef = useRef<HTMLDivElement>(null);
  useSettingsSearch(contentRef, query);

  return (
    <div className="grid items-start gap-6 md:grid-cols-[13rem_minmax(0,1fr)]">
      <div className="space-y-3 md:sticky md:top-4">
        <div className="relative">
          <SearchIcon aria-hidden className="pointer-events-none absolute start-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            type="search"
            aria-label={t("settings.search")}
            placeholder={t("settings.search")}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="ps-8"
          />
        </div>
        <div role="tablist" aria-orientation="vertical" className="flex flex-col gap-0.5">
          {visibleSections.map((s) => {
            const count = form?.counts[s.id] ?? 0;
            const selected = !searching && s.id === active;
            return (
              <button
                key={s.id}
                type="button"
                role="tab"
                aria-selected={selected}
                onClick={() => {
                  setQuery("");
                  setPicked(s.id);
                  void navigate({ to: ".", search: { tab: s.id }, replace: true });
                }}
                className={cn(
                  "flex items-center justify-between gap-2 rounded-md px-3 py-2 text-left text-sm hover:bg-muted",
                  selected && "bg-muted font-medium text-primary",
                )}
              >
                <span className="truncate">{t(`settings.tabs.${s.id}`)}</span>
                {count > 0 ? (
                  <span
                    data-testid={`unsaved-${s.id}`}
                    aria-label={t("saveBar.unsaved", { count })}
                    className="rounded-full bg-primary px-1.5 text-[11px] font-semibold text-primary-foreground tabular-nums"
                  >
                    {count}
                  </span>
                ) : null}
              </button>
            );
          })}
        </div>
      </div>

      <div className="min-w-0 space-y-6">
        <div ref={contentRef} className="space-y-6">
          {visibleSections.map((s) => {
            if (!searching && !visited.has(s.id)) return null;
            const shown = searching || s.id === active;
            return (
              <section
                key={s.id}
                data-settings-section={s.id}
                role="tabpanel"
                aria-label={t(`settings.tabs.${s.id}`)}
                hidden={!shown}
                className="space-y-6"
              >
                {searching ? <h2 className="text-sm font-semibold text-muted-foreground">{t(`settings.tabs.${s.id}`)}</h2> : null}
                <SettingsSection id={s.id}>{s.body}</SettingsSection>
              </section>
            );
          })}
        </div>
        {form ? <SaveBar count={form.total} saving={form.saving} onSave={() => void form.saveAll()} onDiscard={form.discardAll} /> : null}
      </div>
    </div>
  );
}

export function SettingsPage() {
  // The single multi-backend `StorageBackendsCard` is now the ONLY storage UI
  // (the legacy single-backend config card was removed in M8 F); the page
  // shell gates on that same list.
  const backendsQuery = useStorageBackends();
  const auth = useAuth();
  const { t } = useTranslation();
  const canSettings = auth.can("settings:write");
  const isAdmin = auth.can("admin");

  const sections: SectionDef[] = [
    {
      id: "general",
      visible: true,
      body: (
        <div className="space-y-6">
          <AppearanceCard />
          {canSettings && <ExternalLinksCard />}
          {canSettings && <UpdatesCard />}
          {canSettings && <AutomationCard />}
          <EmailPrefsCard />
          <CategoriesSection />
          {canSettings && <PrintCostCard />}
          {auth.can("settings:write") && <SpoolmanCard />}
          {auth.data?.has_password && <ChangePasswordCard />}
          <TwoFactorCard />
        </div>
      ),
    },
    {
      id: "tags",
      visible: true,
      body: <TagManager />,
    },
    {
      id: "storage",
      visible: canSettings,
      body: (
        <div className="space-y-6">
          <StorageBackendsCard />
          <BackupsCard />
          <ArchivePurgeCard />
          <LeftoverBlobsCard />
          <TrashRetentionCard />
          <ScanReport />
        </div>
      ),
    },
    {
      id: "schedules",
      visible: isAdmin,
      body: <SchedulesCard />,
    },
    {
      id: "printer",
      visible: canSettings,
      body: (
        <div className="space-y-6">
          <PrinterEnabledCard />
          <PrinterSetupCard />
          <FailureDetectionCard />
          <ConfirmOutcomeCard />
          <HomeAssistantCard />
          <VirtualPrinterCard />
          <DryingSettingsCard />
          <ScheduledDryingsList />
          <QueueBehaviourCard />
          <QueuePreheatCard />
        </div>
      ),
    },
    {
      id: "notifications",
      visible: canSettings,
      body: <NotificationsPanel />,
    },
    {
      id: "accounts",
      visible: true,
      body: (
        <div className="space-y-6">
          {/* Signpost, kept OUTSIDE the cards grid below: users connect an
              account here and then look for its collections nearby. They
              live on their own page, so say so -- and adding this as a 5th
              grid item would have broken the packing worked out below. */}
          <p className="text-sm text-muted-foreground">
            <Trans
              i18nKey="settings.accountsHint"
              components={{ collections: <Link to="/collections" className="underline" /> }}
            />
          </p>
          <div className="grid gap-6 xl:grid-cols-2">
            {/* Sparse grid auto-placement never backfills: a col-span-2 card
                only avoids stranding a cell if it starts an EVEN number of
                single-column cards in. Placing the Bambu login form (two
                columns wide: email/region + password) right after the
                first pair keeps every row packed:
                [SiteTokens, Printables] / [Bambu (span 2)] /
                [BrowserExtension, SlicerIntegration]. Any future
                single-column card added here would go back to an odd tail
                unless paired with another single or the double is moved. */}
            {/* Shared site accounts: saving them needs settings:write. */}
            {canSettings && (
              <>
                <SiteTokensCard />
                <PrintablesAccountCard />
                <BambuAccountCard className="xl:col-span-2" />
              </>
            )}
            <BrowserExtensionCard />
            <SlicerIntegrationCard />
          </div>
          {canSettings && <MakerWorldProfilesCard />}
        </div>
      ),
    },
    {
      id: "api",
      visible: true,
      body: (
        <div className="space-y-6">
          <ApiKeysCard />
          <ConnectionsCard />
          {isAdmin && <McpSignInCard />}
          <ApiReferenceCard />
        </div>
      ),
    },
    {
      id: "access",
      visible: isAdmin,
      body: (
        <div className="space-y-6">
          <SecurityCard />
          <UsersCard />
          <GroupsCard />
          <OidcProvidersCard />
        </div>
      ),
    },
    {
      id: "server",
      visible: isAdmin,
      body: <ServerTab />,
    },
  ];

  return (
    <PageContainer width="default">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-foreground">{t("settings.title")}</h1>
        <p className="text-sm text-muted-foreground">
          {t("settings.subtitle")}
        </p>
      </div>

      {backendsQuery.isLoading ? (
        <Skeleton className="h-72 w-full rounded-xl" />
      ) : backendsQuery.isError ? (
        <Card className="mx-auto mt-12 max-w-md">
          <CardHeader className="items-center text-center">
            <CardTitle>{t("settings.loadError")}</CardTitle>
            <CardDescription>
              {backendsQuery.error instanceof ApiError ? backendsQuery.error.detail : t("settings.genericError")}
            </CardDescription>
          </CardHeader>
          <div className="flex justify-center pb-4">
            <Button type="button" onClick={() => void backendsQuery.refetch()}>
              {t("settings.retry")}
            </Button>
          </div>
        </Card>
      ) : (
        <SettingsFormProvider>
          <SettingsBody sections={sections} />
        </SettingsFormProvider>
      )}
    </PageContainer>
  );
}
