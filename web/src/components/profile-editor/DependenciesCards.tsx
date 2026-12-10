import { useTranslation } from "react-i18next";

import type { ProfileKind } from "@/api/types";
import { useProfileList } from "@/api/slicing";
import type { EditorCtx } from "@/components/profile-editor/SettingFields";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { Switch } from "@/components/ui/switch";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import {
  currentValue,
  guessCurrentPrinter,
  isLastLocked,
  toggleAll,
  toggleItem,
  valueToText,
  type DepsState,
} from "@/lib/profileEditor";

/** Local state of the two "all" lists, kept by the page and written into the draft on change. */
export interface DepsStates {
  printers: DepsState;
  prints: DepsState;
}

function DepsCard({
  title,
  allLabel,
  note,
  names,
  state,
  fallback,
  onChange,
  conditionKey,
  ctx,
  readOnly,
}: {
  title: string;
  allLabel: string;
  note: string;
  names: string[];
  state: DepsState;
  fallback?: string;
  onChange: (next: DepsState) => void;
  conditionKey: string;
  ctx: EditorCtx;
  readOnly: boolean;
}) {
  const { t } = useTranslation();
  // Entries already selected but absent from the list still show, so they can be unticked.
  const all = [...new Set([...state.selected, ...names])];
  const cond = ctx.settings[conditionKey];
  const condText = cond ? (valueToText(currentValue(conditionKey, cond, ctx.draft)) ?? "") : "";
  return (
    <SettingsCard title={title}>
      <SettingsRow label={allLabel}>
        {(id) => (
          <Switch
            id={id}
            checked={state.all}
            disabled={readOnly}
            onCheckedChange={(on) => onChange(toggleAll(state, on, fallback))}
          />
        )}
      </SettingsRow>
      <SettingsRow label={t("profileEditor.condition")} width="full">
        {(id) => (
          <Input
            id={id}
            value={condText}
            disabled={readOnly || state.all}
            spellCheck={false}
            className="font-mono text-xs"
            onChange={(e) => ctx.edit(conditionKey, e.target.value)}
          />
        )}
      </SettingsRow>
      <div data-testid="deps-list" className="col-span-2 grid max-h-64 grid-cols-subgrid overflow-y-auto">
        {all.map((name) => {
          const locked = isLastLocked(state, name);
          return (
            <SettingsRow key={name} label={name} className={state.all ? "text-muted-foreground opacity-60" : undefined}>
              {(id) => (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <span className="inline-flex">
                      <Checkbox
                        id={id}
                        checked={state.all || state.selected.includes(name)}
                        disabled={readOnly || state.all || locked}
                        onCheckedChange={() => onChange(toggleItem(state, name))}
                      />
                    </span>
                  </TooltipTrigger>
                  {locked ? <TooltipContent>{t("profileEditor.keepOne", { all: allLabel })}</TooltipContent> : null}
                </Tooltip>
              )}
            </SettingsRow>
          );
        })}
      </div>
      <p className="col-span-2 py-2 text-xs text-muted-foreground">{note}</p>
    </SettingsCard>
  );
}

/** Dependencies tab for filament (printers + process) and process (printers) profiles. */
export function DependenciesCards({
  kind,
  profileName,
  states,
  onChange,
  ctx,
}: {
  kind: ProfileKind;
  profileName: string;
  states: DepsStates;
  onChange: (key: "printers" | "prints", next: DepsState) => void;
  ctx: EditorCtx;
}) {
  const { t } = useTranslation();
  const printers = useProfileList("printer", { all: true }, { full: false });
  const process = useProfileList("process", { all: true }, { full: false });
  const printerNames = (printers.data?.items ?? []).map((p) => p.name);
  const processNames = (process.data?.items ?? []).map((p) => p.name);
  return (
    <>
      <DepsCard
        title={t("profileEditor.compatPrinters")}
        allLabel={t("profileEditor.allPrinters")}
        note={states.printers.all ? t("profileEditor.allPrintersNote") : t("profileEditor.printersNote")}
        names={printerNames}
        state={states.printers}
        fallback={guessCurrentPrinter(profileName, printerNames)}
        onChange={(n) => onChange("printers", n)}
        conditionKey="compatible_printers_condition"
        ctx={ctx}
        readOnly={ctx.readOnly}
      />
      {kind === "filament" ? (
        <DepsCard
          title={t("profileEditor.compatProcess")}
          allLabel={t("profileEditor.allProcess")}
          note={states.prints.all ? t("profileEditor.allProcessNote") : t("profileEditor.processNote")}
          names={processNames}
          state={states.prints}
          fallback={processNames[0]}
          onChange={(n) => onChange("prints", n)}
          conditionKey="compatible_prints_condition"
          ctx={ctx}
          readOnly={ctx.readOnly}
        />
      ) : null}
    </>
  );
}
