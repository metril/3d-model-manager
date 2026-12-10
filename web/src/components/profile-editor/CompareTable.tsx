import { useMemo, useState } from "react";
import { PlusIcon, XIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useCompareProfiles, useProfileList } from "@/api/slicing";
import type { ProfileCompareRow, ProfileKind, SettingValue } from "@/api/types";
import type { EditorCtx } from "@/components/profile-editor/SettingFields";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import {
  currentValue,
  humanize,
  matchesQuery,
  onlyDifferences,
  sameValue,
  textToValue,
  valueToText,
} from "@/lib/profileEditor";
import { cn } from "@/lib/utils";

/** The compare table that replaces the cards: this profile (editable), its parent, added profiles. */
export function CompareTable({
  profileId,
  profileName,
  kind,
  parent,
  query,
  ctx,
}: {
  profileId: number;
  profileName: string;
  kind: ProfileKind;
  parent: { id: number; name: string } | null;
  query: string;
  ctx: EditorCtx;
}) {
  const { t } = useTranslation();
  const [added, setAdded] = useState<{ id: number; name: string }[]>([]);
  const [onlyDiff, setOnlyDiff] = useState(true);
  const others = useMemo(
    () => [...(parent ? [{ ...parent, parent: true }] : []), ...added.map((a) => ({ ...a, parent: false }))],
    [parent, added],
  );
  const ids = [profileId, ...others.map((o) => o.id)];
  const compare = useCompareProfiles(ids.length >= 2 ? ids : []);

  const mine = (row: ProfileCompareRow): SettingValue | null => {
    const s = ctx.settings[row.key];
    return s ? currentValue(row.key, s, ctx.draft) : (row.values[String(profileId)] ?? null);
  };

  const rows = useMemo(() => {
    let r = compare.data?.rows ?? [];
    r = r.filter((row) => matchesQuery(row.key, query));
    return onlyDiff ? onlyDifferences(r, profileId, mine) : r;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [compare.data, query, onlyDiff, profileId, ctx.draft, ctx.settings]);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="mr-1 text-sm text-muted-foreground">{t("profileEditor.compareWith")}</span>
        {parent ? (
          <span className="inline-flex h-7 items-center rounded-full bg-muted px-2.5 text-xs">
            {t("profileEditor.parentPill", { name: parent.name })}
          </span>
        ) : null}
        {added.map((a) => (
          <span key={a.id} className="inline-flex h-7 items-center gap-1 rounded-full bg-muted pl-2.5 pr-1 text-xs">
            {a.name}
            <button
              type="button"
              aria-label={t("profileEditor.removeProfile", { name: a.name })}
              className="inline-flex size-5 items-center justify-center rounded-full text-muted-foreground hover:text-foreground"
              onClick={() => setAdded(added.filter((x) => x.id !== a.id))}
            >
              <XIcon className="size-3" />
            </button>
          </span>
        ))}
        <AddProfile kind={kind} exclude={ids} onPick={(p) => setAdded([...added, p])} />
        <span className="flex-1" />
        <label className="inline-flex items-center gap-2.5 text-sm">
          {t("profileEditor.onlyDifferences")}
          <Switch checked={onlyDiff} onCheckedChange={setOnlyDiff} aria-label={t("profileEditor.onlyDifferences")} />
        </label>
      </div>

      {ids.length < 2 ? (
        <p className="rounded-xl border p-6 text-center text-sm text-muted-foreground">{t("profileEditor.compareEmpty")}</p>
      ) : compare.isLoading ? (
        <Skeleton className="h-48 w-full rounded-xl" />
      ) : compare.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {t("profileEditor.compareFailed")}
        </p>
      ) : (
        <div className="max-h-[calc(100vh-18rem)] min-h-40 overflow-auto rounded-xl border">
          <table className="w-full border-separate border-spacing-0 text-[13px]">
            <thead>
              <tr>
                <th className="sticky top-0 z-10 border-b bg-card px-3.5 py-2.5 text-left font-semibold">{t("profileEditor.setting")}</th>
                {ids.map((id, i) => (
                  <th key={id} className="sticky top-0 z-10 max-w-64 truncate border-b bg-card px-3.5 py-2.5 text-left font-semibold" title={i === 0 ? profileName : others[i - 1].name}>
                    {i === 0 ? t("profileEditor.thisProfile") : others[i - 1].name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={ids.length + 1} className="p-6 text-center text-muted-foreground">
                    {t("profileEditor.noDifferences")}
                  </td>
                </tr>
              ) : (
                rows.map((row, i) => {
                  const prev = rows[i - 1];
                  const header = !prev || prev.tab !== row.tab || prev.group !== row.group;
                  return (
                    <CompareRowView key={row.key} row={row} header={header} cols={ids} thisId={profileId} mine={mine(row)} ctx={ctx} />
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function CompareRowView({
  row,
  header,
  cols,
  thisId,
  mine,
  ctx,
}: {
  row: ProfileCompareRow;
  header: boolean;
  cols: number[];
  thisId: number;
  mine: SettingValue | null;
  ctx: EditorCtx;
}) {
  const saved = ctx.settings[row.key];
  return (
    <>
      {header ? (
        <tr>
          <td colSpan={cols.length + 1} className="bg-muted/50 px-3.5 py-1.5 text-xs font-semibold text-muted-foreground">
            {row.tab} · {row.group}
          </td>
        </tr>
      ) : null}
      <tr className="hover:bg-muted/40">
        <td className="whitespace-nowrap border-b px-3.5 py-1 text-muted-foreground" title={row.key}>
          {humanize(row.key)}
        </td>
        {cols.map((id) => {
          if (id === thisId) {
            const text = valueToText(mine);
            return (
              <td key={id} className="border-b px-2 py-1">
                {saved && text !== null && !text.includes("\n") ? (
                  <Input
                    aria-label={humanize(row.key)}
                    className="h-7 min-w-24 font-mono text-xs"
                    value={text}
                    disabled={ctx.readOnly}
                    onChange={(e) => {
                      const v = textToValue(saved.value, e.target.value);
                      if (v !== undefined) ctx.edit(row.key, v);
                    }}
                  />
                ) : (
                  <span className="px-2 font-mono text-xs text-muted-foreground">{text || "—"}</span>
                )}
              </td>
            );
          }
          const v = row.values[String(id)] ?? null;
          const text = valueToText(v);
          const differs = !sameValue(v, mine);
          return (
            <td
              key={id}
              data-differs={differs ? "true" : undefined}
              className={cn("border-b px-3.5 py-1 font-mono text-xs", differs && "text-amber-500")}
            >
              {v == null ? "—" : text === "" ? "·" : (text ?? "…")}
            </td>
          );
        })}
      </tr>
    </>
  );
}

function AddProfile({
  kind,
  exclude,
  onPick,
}: {
  kind: ProfileKind;
  exclude: number[];
  onPick: (p: { id: number; name: string }) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const list = useProfileList(kind, { all: true, q: q || undefined }, { full: false });
  const items = (list.data?.items ?? []).filter((p) => !exclude.includes(p.id)).slice(0, 50);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button type="button" size="sm" variant="outline">
          <PlusIcon className="size-3.5" />
          {t("profileEditor.addProfile")}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-80 p-2">
        <Input
          autoFocus
          value={q}
          placeholder={t("profileEditor.searchProfiles")}
          aria-label={t("profileEditor.searchProfiles")}
          onChange={(e) => setQ(e.target.value)}
        />
        <ul className="mt-2 max-h-64 overflow-y-auto">
          {items.length === 0 ? (
            <li className="px-2 py-3 text-center text-xs text-muted-foreground">{t("profileEditor.noProfiles")}</li>
          ) : (
            items.map((p) => (
              <li key={p.id}>
                <button
                  type="button"
                  className="w-full truncate rounded px-2 py-1.5 text-left text-sm hover:bg-muted"
                  onClick={() => {
                    onPick({ id: p.id, name: p.name });
                    setOpen(false);
                    setQ("");
                  }}
                >
                  {p.name}
                </button>
              </li>
            ))
          )}
        </ul>
      </PopoverContent>
    </Popover>
  );
}
