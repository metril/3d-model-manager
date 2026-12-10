import { useTranslation } from "react-i18next";
import { RotateCcwIcon } from "lucide-react";

import type { ProfileSetting, SettingValue } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { SettingsRow } from "@/components/ui/settings-row";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { isCompactText } from "@/lib/profileLabels";
import {
  boolOf,
  boolToValue,
  currentValue,
  humanize,
  isBoolSetting,
  isChangedFromParent,
  isGcodeKey,
  isNil,
  isNotesKey,
  isNumericText,
  isTextEditable,
  pairUp,
  textToValue,
  unitFor,
  valueToText,
  type Draft,
} from "@/lib/profileEditor";

/** What every field needs from the editor page. */
export interface EditorCtx {
  settings: Record<string, ProfileSetting>;
  draft: Draft;
  hasParent: boolean;
  readOnly: boolean;
  edit: (key: string, value: SettingValue) => void;
  reset: (key: string) => void;
}

function NumberInput({
  id,
  value,
  unit,
  label,
  disabled,
  onChange,
}: {
  id?: string;
  value: string;
  unit: string | null;
  label: string;
  disabled?: boolean;
  onChange: (text: string) => void;
}) {
  return (
    <div className="relative w-[110px] shrink-0">
      <Input
        id={id}
        aria-label={label}
        value={value}
        disabled={disabled}
        inputMode="decimal"
        style={unit ? { paddingRight: `${unit.length * 7 + 16}px` } : undefined}
        className="text-right"
        onChange={(e) => onChange(e.target.value)}
      />
      {unit ? (
        <span className="pointer-events-none absolute inset-y-0 right-2 flex items-center text-xs text-muted-foreground">
          {unit}
        </span>
      ) : null}
    </div>
  );
}

function wasText(s: ProfileSetting): string {
  return valueToText(s.parent_value) ?? "";
}

/** One setting as a row; picks switch / compact number / full text / G-code by value type. */
export function FieldRow({ k, ctx, override }: { k: string; ctx: EditorCtx; override?: boolean }) {
  const { t } = useTranslation();
  const s = ctx.settings[k];
  const v = currentValue(k, s, ctx.draft);
  const changed = isChangedFromParent(k, s, ctx.draft, ctx.hasParent);
  const label = humanize(k);
  const common = {
    label,
    changed,
    was: t("profileEditor.was", { value: wasText(s) }),
    resetLabel: t("profileEditor.reset", { name: label }),
    onReset: ctx.readOnly ? undefined : () => ctx.reset(k),
  };

  if (override) return <OverrideRow k={k} ctx={ctx} />;

  if (isGcodeKey(k) || isNotesKey(k)) {
    const text = valueToText(v) ?? "";
    return (
      <div className="col-span-2 flex flex-col gap-1.5 py-2">
        <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
          <span className="flex items-center gap-1.5">
            <span aria-hidden className={`size-1.5 rounded-full ${changed ? "bg-primary" : "bg-transparent"}`} />
            {label}
          </span>
          {changed && !ctx.readOnly ? (
            <Button type="button" size="xs" variant="ghost" onClick={() => ctx.reset(k)}>
              <RotateCcwIcon className="size-3" />
              {t("profileEditor.resetShort")}
            </Button>
          ) : null}
        </div>
        <Textarea
          aria-label={label}
          value={text}
          disabled={ctx.readOnly || !isTextEditable(v)}
          rows={isGcodeKey(k) ? 9 : 6}
          spellCheck={false}
          className={`${isGcodeKey(k) ? "font-mono text-xs leading-relaxed" : ""} ${changed ? "border-primary" : ""}`}
          onChange={(e) => {
            const next = textToValue(s.value, e.target.value);
            if (next !== undefined) ctx.edit(k, next);
          }}
        />
      </div>
    );
  }

  if (isBoolSetting(k, s.value)) {
    return (
      <SettingsRow {...common}>
        {(id) => (
          <Switch id={id} checked={boolOf(v)} disabled={ctx.readOnly} onCheckedChange={(on) => ctx.edit(k, boolToValue(s.value, on))} />
        )}
      </SettingsRow>
    );
  }

  const text = valueToText(v);
  if (text === null) {
    return (
      <SettingsRow {...common} width="full">
        <span className="text-xs text-muted-foreground">{t("profileEditor.readOnlyValue")}</span>
      </SettingsRow>
    );
  }
  const numeric = text === "" ? typeof s.value !== "string" || isNumericText(valueToText(s.value) ?? "") : isNumericText(text.split(",")[0]);
  const multi = Array.isArray(s.value) && s.value.length > 1;
  const onText = (next: string) => {
    const value = textToValue(s.value, next);
    if (value !== undefined) ctx.edit(k, value);
  };
  if (numeric && !multi) {
    return (
      <SettingsRow {...common}>
        {(id) => <NumberInput id={id} label={label} value={text} unit={unitFor(k)} disabled={ctx.readOnly} onChange={onText} />}
      </SettingsRow>
    );
  }
  const compact = !multi && isCompactText(k, valueToText(s.value) ?? "");
  return (
    <SettingsRow {...common} width={compact ? "compact" : "full"}>
      {(id) => <Input id={id} value={text} title={text} disabled={ctx.readOnly} onChange={(e) => onText(e.target.value)} />}
    </SettingsRow>
  );
}

/** Setting override: a tick box; unticked shows the inherited value greyed out ("nil" in Orca). */
function OverrideRow({ k, ctx }: { k: string; ctx: EditorCtx }) {
  const { t } = useTranslation();
  const s = ctx.settings[k];
  const v = currentValue(k, s, ctx.draft);
  const on = !isNil(v);
  const label = humanize(k);
  const changed = isChangedFromParent(k, s, ctx.draft, ctx.hasParent);
  const shown = on ? v : !isNil(s.parent_value) ? (s.parent_value as SettingValue) : null;
  const text = valueToText(shown) ?? "";
  const isBool = isBoolSetting(k, on ? v : (shown ?? "0"));

  function toggle(next: boolean) {
    if (next) {
      const seed = !isNil(s.parent_value) ? (s.parent_value as SettingValue) : Array.isArray(s.value) ? ["0"] : "0";
      ctx.edit(k, seed);
    } else {
      ctx.edit(k, Array.isArray(s.value) ? s.value.map(() => "nil") : "nil");
    }
  }

  return (
    <SettingsRow
      label={label}
      changed={changed}
      resetLabel={t("profileEditor.reset", { name: label })}
      onReset={ctx.readOnly ? undefined : () => ctx.reset(k)}
      width="full"
      className={on ? undefined : "text-muted-foreground"}
    >
      {(id) => (
        <div className="flex items-center gap-3">
          <Checkbox
            aria-label={t("profileEditor.override", { name: label })}
            checked={on}
            disabled={ctx.readOnly}
            onCheckedChange={(c) => toggle(c === true)}
          />
          {isBool && shown ? (
            <Switch id={id} checked={boolOf(shown)} disabled={!on || ctx.readOnly} onCheckedChange={(b) => ctx.edit(k, boolToValue(s.value, b))} className={on ? "" : "opacity-45"} />
          ) : (
            <div className={on ? "" : "opacity-45"}>
              <NumberInput
                id={id}
                label={label}
                value={text}
                unit={unitFor(k)}
                disabled={!on || ctx.readOnly}
                onChange={(next) => {
                  const value = textToValue(s.value, next);
                  if (value !== undefined) ctx.edit(k, value);
                }}
              />
            </div>
          )}
          {changed ? (
            <span className="min-w-0 truncate text-xs text-muted-foreground">
              {isNil(s.parent_value) ? t("profileEditor.notOverridden") : t("profileEditor.was", { value: wasText(s) })}
            </span>
          ) : null}
        </div>
      )}
    </SettingsRow>
  );
}

/** First-layer / other-layers pair: two compact columns on one row. */
export function PairRow({ first, other, ctx }: { first: string; other: string; ctx: EditorCtx }) {
  const { t } = useTranslation();
  const a = ctx.settings[first];
  const b = ctx.settings[other];
  const label = humanize(other);
  const changed = isChangedFromParent(first, a, ctx.draft, ctx.hasParent) || isChangedFromParent(other, b, ctx.draft, ctx.hasParent);
  const unit = unitFor(other);
  const cell = (k: string, s: ProfileSetting, ariaLabel: string) => (
    <NumberInput
      label={ariaLabel}
      value={valueToText(currentValue(k, s, ctx.draft)) ?? ""}
      unit={unit}
      disabled={ctx.readOnly}
      onChange={(text) => {
        const value = textToValue(s.value, text);
        if (value !== undefined) ctx.edit(k, value);
      }}
    />
  );
  return (
    <SettingsRow
      label={label}
      width="full"
      changed={changed}
      was={t("profileEditor.was", { value: `${wasText(a)} / ${wasText(b)}` })}
      resetLabel={t("profileEditor.reset", { name: label })}
      onReset={
        ctx.readOnly
          ? undefined
          : () => {
              ctx.reset(first);
              ctx.reset(other);
            }
      }
    >
      <div className="flex gap-2">
        {cell(first, a, t("profileEditor.firstLayerOf", { name: label }))}
        {cell(other, b, t("profileEditor.otherLayersOf", { name: label }))}
      </div>
    </SettingsRow>
  );
}

/** Rows of one card: pair rows first, then the remaining keys in map order. */
export function CardRows({ keys, ctx, override }: { keys: string[]; ctx: EditorCtx; override?: boolean }) {
  const { t } = useTranslation();
  const { pairs, rest } = pairUp(keys);
  return (
    <>
      {pairs.length ? (
        <div className="col-span-2 grid grid-cols-subgrid pt-1 text-[11px] text-muted-foreground">
          <span />
          <span className="flex gap-2">
            <span className="w-[110px] px-1">{t("profileEditor.firstLayer")}</span>
            <span className="w-[110px] px-1">{t("profileEditor.otherLayers")}</span>
          </span>
        </div>
      ) : null}
      {pairs.map(([f, o]) => (
        <PairRow key={o} first={f} other={o} ctx={ctx} />
      ))}
      {rest.map((k) => (
        <FieldRow key={k} k={k} ctx={ctx} override={override} />
      ))}
    </>
  );
}
