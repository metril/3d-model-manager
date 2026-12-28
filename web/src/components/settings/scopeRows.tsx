/** A scope as a tick-box row, and the name + scope column of what has them. */
import { useTranslation } from "react-i18next";

import type { ApiKeyScope } from "@/api/apiKeys";
import { inScopeOrder, scopeHintKey, scopeNameKey } from "@/components/settings/apiKeyAreas";
import { Checkbox } from "@/components/ui/checkbox";

/** Tick box, name, what it covers, scope. On phones the middle two stack. */
export function ScopeRow({
  id,
  scope,
  note,
  hint = true,
  checked,
  disabled,
  onChange,
}: {
  id: string;
  scope: ApiKeyScope;
  /** Said before what it covers. */
  note?: string;
  /** False leaves only the note. */
  hint?: boolean;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  const { t } = useTranslation();
  return (
    <label
      htmlFor={id}
      className="grid cursor-pointer grid-cols-[1rem_minmax(0,1fr)_4.5rem] items-start gap-x-2.5 py-2 text-sm has-disabled:cursor-default sm:grid-cols-[1rem_9.375rem_minmax(0,1fr)_4.5rem]"
    >
      <Checkbox
        id={id}
        className="col-start-1 row-start-1 mt-0.5"
        aria-labelledby={`${id}-name`}
        aria-describedby={`${id}-hint`}
        checked={checked}
        disabled={disabled}
        onCheckedChange={(v) => onChange(v === true)}
      />
      <span id={`${id}-name`} className="col-start-2 row-start-1">
        {t(scopeNameKey(scope))}
      </span>
      <span
        id={`${id}-hint`}
        className="col-span-2 col-start-2 row-start-2 text-[13px] leading-5 text-muted-foreground sm:relative sm:top-px sm:col-span-1 sm:col-start-3 sm:row-start-1"
      >
        {[note, hint && t(scopeHintKey(scope))].filter(Boolean).join(" ")}
      </span>
      <code className="col-start-3 row-start-1 font-mono text-xs leading-5 text-muted-foreground sm:col-start-4">{scope}</code>
    </label>
  );
}

/** What has scopes: about, the scopes, the buttons. One template, so the columns line up down a list. */
export const SCOPED_ITEM = "grid gap-x-4 gap-y-2 py-3 first:pt-0 last:pb-0 @xl:grid-cols-[13rem_minmax(0,1fr)_5rem]";

export function ScopeList({ scopes, of }: { scopes: ApiKeyScope[]; of: string }) {
  const { t } = useTranslation();
  return (
    <ul aria-label={t("apiKeys.scopesOf", { label: of })} className="min-w-0 self-start text-sm">
      {inScopeOrder(scopes).map((scope) => (
        <li key={scope} className="grid grid-cols-[minmax(0,1fr)_4.5rem] gap-x-2.5">
          <span>{t(scopeNameKey(scope))}</span>
          <code className="font-mono text-xs leading-5 text-muted-foreground">{scope}</code>
        </li>
      ))}
    </ul>
  );
}
