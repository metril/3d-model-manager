import { EyeIcon, EyeOffIcon, FocusIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { AssemblyComponent, AssemblyGroup } from "@/api/assemblies";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { AssemblyViewState, NodeRef } from "@/components/viewer/assembly/useAssemblyView";
import { cn } from "@/lib/utils";

/** Groups and components: select, hide, isolate. Component state badges; a part
 * that isn't drawn is still listed. */
export function AssemblyPartsTree({ state }: { state: AssemblyViewState }) {
  const { t } = useTranslation();
  const { groups, components } = state.doc;

  const row = (ref: NodeRef, name: string, depth: number, component?: AssemblyComponent) => {
    const ids = state.under(ref);
    const badge = component && state.badges.get(component.id);
    const drawn = ids.some((id) => state.scene.instances.some((i) => i.componentId === id));
    const off = ids.length > 0 && ids.every((id) => state.hidden.has(id));
    const solo = state.isolated?.id === ref.id && state.isolated.kind === ref.kind;
    const selected = state.selectedRef?.id === ref.id && state.selectedRef.kind === ref.kind;
    const copies = component?.placements?.length ?? 1;
    return (
      <div className="flex items-center gap-1" style={{ paddingLeft: depth * 12 }}>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          className={cn(!drawn && "invisible")}
          aria-pressed={!off}
          aria-label={t(off ? "viewer.assembly.show" : "viewer.assembly.hide", { name })}
          onClick={() => state.toggleHidden(ref)}
        >
          {off ? <EyeOffIcon className="text-muted-foreground" /> : <EyeIcon />}
        </Button>
        <button
          type="button"
          aria-pressed={selected}
          onClick={() => state.select(ref)}
          title={name}
          className={cn(
            "flex h-7 min-w-0 flex-1 items-center gap-1.5 rounded-sm px-1.5 text-left text-xs outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50",
            selected && "bg-muted",
            !component && "font-medium",
            off && "text-muted-foreground",
          )}
        >
          <span className="truncate">{name}</span>
          {copies > 1 && <span className="shrink-0 text-muted-foreground">×{copies}</span>}
          {badge && (
            <Badge variant={badge === "failed" || badge === "missing" ? "destructive" : "outline"} className="ml-auto shrink-0">
              {t(`viewer.assembly.badge.${badge}`)}
            </Badge>
          )}
        </button>
        <Button
          type="button"
          variant={solo ? "secondary" : "ghost"}
          size="icon-sm"
          className={cn(!drawn && "invisible")}
          aria-pressed={solo}
          aria-label={t("viewer.assembly.isolate", { name })}
          title={t("viewer.assembly.isolate", { name })}
          onClick={() => state.toggleIsolated(ref)}
        >
          <FocusIcon />
        </Button>
      </div>
    );
  };

  const branch = (parent: string | null, depth: number): React.ReactNode => (
    <>
      {groups
        .filter((g: AssemblyGroup) => (g.parent ?? null) === parent)
        .map((g) => (
          <li key={`g:${g.id}`}>
            {row({ id: g.id, kind: "group" }, g.name, depth)}
            <ul>{branch(g.id, depth + 1)}</ul>
          </li>
        ))}
      {components
        .filter((c) => (c.group ?? null) === parent)
        .map((c) => (
          <li key={`c:${c.id}`}>{row({ id: c.id, kind: "component" }, c.name, depth, c)}</li>
        ))}
    </>
  );

  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center justify-between">
        <span className="px-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">{t("viewer.assembly.parts")}</span>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className={cn(!state.canShowAll && "invisible")}
          onClick={state.showAll}
        >
          {t("viewer.assembly.showAll")}
        </Button>
      </div>
      <ul aria-label={t("viewer.assembly.parts")}>{branch(null, 0)}</ul>
    </div>
  );
}
