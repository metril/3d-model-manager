/** The inventory pages' layout: filters beside a toolbar that stays in view and a bordered list. */
import { useMemo, useState, type ReactNode } from "react";
import { SearchIcon, SlidersHorizontalIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { FILTERS_REM, useSidebarPrefs, type SidebarPrefs } from "@/hooks/useSidebarPrefs";
import { cn } from "@/lib/utils";

export function ListLayout({ sidebar, prefsKey, filtersOn, search, onSearch, searchLabel, placeholder, actions, actionsClassName = "auto-cols-fr grid-flow-col", header, pinHeader, cardClassName, children }: {
  sidebar: (prefs: SidebarPrefs, className: string) => ReactNode;
  prefsKey: string;
  filtersOn: number;
  search: string;
  onSearch: (q: string) => void;
  searchLabel: string;
  placeholder: string;
  actions: ReactNode;
  /** How the actions share a phone's row. */
  actionsClassName?: string;
  /** The count bar on top of the card; sticks with the toolbar on wide screens. */
  header: ReactNode;
  /** Keeps the header in view on a phone too: it is a selection bar with something selected. */
  pinHeader?: boolean;
  cardClassName?: string;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const prefs = useSidebarPrefs(prefsKey, false, FILTERS_REM);
  const [open, setOpen] = useState(false);
  const sheetPrefs = useMemo<SidebarPrefs>(() => ({ collapsed: false, rem: 20, setCollapsed: (c) => c && setOpen(false), setRem: () => undefined }), []);
  return (
    <div className="flex items-start gap-4">
      <div className="sticky -top-6 -mt-6 hidden shrink-0 bg-background pt-6 md:block">
        <div className="flex max-h-[calc(100dvh-6.5rem)] overflow-hidden rounded-lg border bg-card/40 has-data-[collapsed=true]:h-auto has-data-[collapsed=true]:overflow-visible has-data-[collapsed=true]:rounded-none has-data-[collapsed=true]:border-0 has-data-[collapsed=true]:bg-transparent">
          {sidebar(prefs, "border-r-0")}
        </div>
      </div>
      <div className="min-w-0 flex-1">
        <div className={cn("md:sticky md:-top-6 md:z-20 md:-mt-6 md:block md:bg-background", pinHeader ? "sticky -top-6 z-20 -mt-6 bg-background" : "contents")}>
          <div className={cn("-mx-1 bg-background px-1 pt-6 pb-3 md:static md:mt-0", !pinHeader && "sticky -top-6 z-20 -mt-6")}>
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative min-w-40 flex-1 basis-0 sm:max-w-sm">
                <SearchIcon className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
                <Input aria-label={searchLabel} className="pl-8" maxLength={200} placeholder={placeholder} value={search} onChange={(e) => onSearch(e.target.value)} />
              </div>
              <div className="md:hidden">
                <Sheet open={open} onOpenChange={setOpen}>
                  <SheetTrigger asChild>
                    <Button type="button" variant="outline">
                      <SlidersHorizontalIcon /> {t("library.filters")}
                      {filtersOn > 0 && <Badge variant="secondary">{filtersOn}</Badge>}
                    </Button>
                  </SheetTrigger>
                  <SheetContent side="left" className="w-80 max-w-[85vw] p-0">
                    <SheetHeader className="sr-only">
                      <SheetTitle>{t("library.filters")}</SheetTitle>
                      <SheetDescription>{t("common.narrowList")}</SheetDescription>
                    </SheetHeader>
                    {sidebar(sheetPrefs, "!w-full border-r-0")}
                  </SheetContent>
                </Sheet>
              </div>
              {actions && <div className={cn("grid w-full gap-2 sm:ml-auto sm:flex sm:w-auto", actionsClassName)}>{actions}</div>}
            </div>
          </div>
          {header}
        </div>
        <div className={cn("overflow-hidden rounded-b-xl border border-t-0 bg-card text-sm [&_td:first-child]:pl-4 [&_th:first-child]:pl-4", cardClassName)}>{children}</div>
      </div>
    </div>
  );
}
