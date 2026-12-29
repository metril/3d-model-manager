import { useEffect, useState, type ComponentProps, type ReactNode } from "react";
import type { DockviewApi } from "dockview-react";
import { LayoutPanelLeftIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { setLayoutLocked } from "@/lib/layoutLock";

export interface LayoutMenuPanels {
  api: DockviewApi;
  ids: readonly string[];
  titleKeys: Record<string, string>;
  add: (api: DockviewApi, id: never) => void;
}

/** The items of the Layout menu: rearrange (unlocks), show/hide panels, reset. */
export function LayoutItems({
  panels,
  onReset,
  canEdit = true,
  children,
}: {
  panels?: LayoutMenuPanels;
  onReset: () => void;
  /** False hides Rearrange/panels/Reset (e.g. the classic, non-dock page). */
  canEdit?: boolean;
  /** Extra items (e.g. a view-mode radio group), rendered above the layout items. */
  children?: ReactNode;
}) {
  const { t } = useTranslation();
  const api = panels?.api;
  const [present, setPresent] = useState(() => new Set(api?.panels.map((p) => p.id)));

  useEffect(() => {
    if (!api) return;
    const sync = () => setPresent(new Set(api.panels.map((p) => p.id)));
    sync();
    const subs = [api.onDidAddPanel(sync), api.onDidRemovePanel(sync), api.onDidLayoutFromJSON(sync)];
    return () => subs.forEach((sub) => sub.dispose());
  }, [api]);

  return (
    <>
      {children}
      {children && canEdit ? <DropdownMenuSeparator /> : null}
      {canEdit ? <DropdownMenuItem onSelect={() => setLayoutLocked(false)}>{t("layout.rearrange")}</DropdownMenuItem> : null}
      {canEdit && panels ? <DropdownMenuSeparator /> : null}
      {canEdit && panels?.ids.map((id) => (
        <DropdownMenuCheckboxItem
          key={id}
          checked={present.has(id)}
          onSelect={(event) => event.preventDefault()}
          onCheckedChange={(checked) => {
            if (checked) panels.add(panels.api, id as never);
            else panels.api.getPanel(id)?.api.close();
          }}
        >
          {t(panels.titleKeys[id])}
        </DropdownMenuCheckboxItem>
      ))}
      {canEdit ? <DropdownMenuSeparator /> : null}
      {canEdit ? <DropdownMenuItem onSelect={onReset}>{t("layout.reset")}</DropdownMenuItem> : null}
    </>
  );
}

/** One "Layout" menu for docks and the stats grid. */
export function LayoutMenu(props: ComponentProps<typeof LayoutItems>) {
  const { t } = useTranslation();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="outline" size="sm">
          <LayoutPanelLeftIcon />
          {t("layout.menu")}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <LayoutItems {...props} />
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
