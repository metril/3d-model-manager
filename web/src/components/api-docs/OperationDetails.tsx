/** An opened route: inputs, fields, curl, documented and live responses. */
import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import type { PrinterOut } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import {
  API_BASE,
  bodyOf,
  buildCurl,
  isStream,
  resolve,
  typeLabel,
  type OpenApi,
  type Operation,
  type Parameter,
  type RequestDraft,
  type Schema,
} from "@/components/api-docs/openapi";
import { Description, Prose } from "@/components/api-docs/parts";
import { sendRequest, type Reply } from "@/components/api-docs/request";
import { LiveResponse } from "@/components/api-docs/response";
import type { ApiKeyCheck } from "@/components/api-docs/useApiKeyCheck";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { nativeSelectClass } from "@/components/ui/native-select";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

const PRINTER = "printer_id";

/** Requests that are asked about first, and what each would do. Any DELETE is
 * asked about too. */
const CONFIRM: Record<string, { text: string; when?: (values: Record<string, string>) => boolean }> = {
  "DELETE /queue/{entry_id}": { text: "apiDocs.confirm.dequeue" },
  "POST /printers/{printer_id}/stop": { text: "apiDocs.confirm.stop" },
  "POST /printers/{printer_id}/print": { text: "apiDocs.confirm.print" },
  "PUT /uploads": { text: "apiDocs.confirm.replace", when: (values) => values["query:replace"] === "true" },
};

function parseJson(text: string): { ok: boolean; value?: unknown } {
  if (!text.trim()) return { ok: true };
  try {
    return { ok: true, value: JSON.parse(text) as unknown };
  } catch {
    return { ok: false };
  }
}

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

export function OperationDetails({
  op,
  doc,
  apiKey,
  printers,
}: {
  op: Operation;
  doc: OpenApi;
  apiKey: ApiKeyCheck;
  printers: PrinterOut[];
}) {
  const { t } = useTranslation();
  const id = useId();
  const body = bodyOf(op, doc);
  const params = op.parameters ?? [];
  const seed = body?.kind === "json" ? JSON.stringify(body.example ?? {}, null, 2) : "";

  const [values, setValues] = useState<Record<string, string>>({});
  const [text, setText] = useState(seed);
  const [file, setFile] = useState<File | null>(null);
  // Remounts the file input on Reset, which is the only way to empty it.
  const [resets, setResets] = useState(0);
  // The last Send, and the key generation it was made under; no reply yet while in flight.
  const [sent, setSent] = useState<{ generation: number; reply?: Reply } | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [copied, setCopied] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const { result, secret, generation } = apiKey;
  // A key change or closing the row drops the request in flight.
  useEffect(() => () => pending.current?.abort(), [generation]);
  const current = sent?.generation === generation ? sent : null;
  const reply = current?.reply ?? null;
  const sending = current !== null && !current.reply;
  const info = result.status === "ok" ? result.info : null;
  const covered = info?.printer_ids
    ? info.printer_ids.map((pid) => ({
        id: pid,
        name: printers.find((p) => p.id === pid)?.name ?? t("apiDocs.printerFallback", { id: pid }),
      }))
    : printers;
  const isCovered = (value: unknown) => covered.some((p) => String(p.id) === String(value));

  const valueOf = (p: Parameter) => {
    const value = values[`${p.in}:${p.name}`] ?? "";
    return p.name === PRINTER && !isCovered(value) ? "" : value;
  };

  const json = body?.kind === "json" ? parseJson(text) : null;
  const jsonObject = json?.ok && isObject(json.value) ? json.value : null;
  const bodyHasPrinter = body?.kind === "json" && PRINTER in (body.schema.properties ?? {});

  const bodyPrinter = jsonObject?.[PRINTER] ?? null;
  const unreachable = !!info?.printer_ids && bodyPrinter !== null && !isCovered(bodyPrinter);
  const queueing = op.method === "POST" && op.path === "/queue";

  function setPrinter(value: string) {
    const next = { ...jsonObject };
    if (value) next[PRINTER] = Number(value);
    else delete next[PRINTER];
    setText(JSON.stringify(next, null, 2));
  }

  // The request the inputs describe; `$KEY` stands in for the key in curl.
  let path = op.path;
  const query = new URLSearchParams();
  const headers: Record<string, string> = {};
  for (const p of params) {
    const value = valueOf(p);
    if (p.in === "path") path = path.replace(`{${p.name}}`, value ? encodeURIComponent(value) : `{${p.name}}`);
    else if (value && p.in === "query") query.append(p.name, value);
    else if (value && p.in === "header") headers[p.name] = value;
  }
  const url = `${window.location.origin}${API_BASE}${path}${query.size ? `?${query}` : ""}`;
  const draft: RequestDraft = { method: op.method, url, headers };
  if (body?.kind === "json") {
    if (text.trim()) {
      headers["Content-Type"] = "application/json";
      draft.json = json?.ok ? JSON.stringify(json.value) : text;
    }
  } else if (body?.kind === "binary") {
    headers["Content-Type"] = body.contentType;
    draft.file = file?.name ?? "FILE";
  } else if (body?.kind === "multipart") {
    draft.form = { field: body.field, file: file?.name ?? "FILE" };
  }
  const curl = buildCurl(draft);

  const missing = params.find((p) => (p.required || p.in === "path") && !valueOf(p));
  const reason = !secret
    ? t("apiDocs.needsKey")
    : info && op.scope !== "any" && !info.scopes.includes(op.scope)
      ? t("apiDocs.lacks", { scope: op.scope })
      : !info
        ? t("apiDocs.needsWorking")
        : json && !json.ok
          ? t("apiDocs.badJson")
          : unreachable
            ? t("apiDocs.printerUnreachable")
            : missing
            ? missing.name === PRINTER
              ? t("apiDocs.choosePrinter")
              : t("apiDocs.fillIn", { name: missing.name })
            : queueing && info.printer_ids && bodyPrinter === null
              ? t("apiDocs.choosePrinter")
              : body && body.kind !== "json" && body.required && !file
                ? t("apiDocs.chooseFile")
                : null;

  async function send() {
    pending.current?.abort();
    const controller = (pending.current = new AbortController());
    setSent({ generation });
    let payload: BodyInit | undefined = body?.kind === "json" && text.trim() ? text : undefined;
    if (body?.kind === "binary") payload = file ?? undefined;
    if (body?.kind === "multipart" && file) {
      payload = new FormData();
      payload.append(body.field, file);
    }
    const next = await sendRequest(
      url,
      { method: op.method, headers: { ...headers, "X-API-Key": secret }, body: payload, signal: controller.signal },
      (response) => apiKey.reject(response, secret),
    );
    if (controller.signal.aborted) return;
    setSent({ generation, reply: next });
  }

  function copy() {
    void navigator.clipboard.writeText(curl).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    });
  }

  const fields = body?.kind === "json" ? Object.entries(body.schema.properties ?? {}) : [];
  const example = body?.kind === "json" && isObject(body.example) ? body.example : null;
  const common = example ? fields.filter(([name]) => name in example) : fields;
  const more = example ? fields.filter(([name]) => !(name in example)) : [];
  const required = new Set(body?.kind === "json" ? body.schema.required : []);
  const fieldList = (list: [string, Schema][]) => (
    <dl className="divide-y divide-border">
      {list.map(([name, schema]) => (
        <Field key={name} name={name} schema={schema} doc={doc} required={required.has(name)} />
      ))}
    </dl>
  );
  const stream = isStream(op);
  const rule = CONFIRM[`${op.method} ${op.path}`] ?? (op.method === "DELETE" ? { text: "apiDocs.confirm.delete" } : null);
  const asks = rule && (rule.when?.(values) ?? true);
  const printerName = (pid: unknown) =>
    printers.find((p) => String(p.id) === String(pid))?.name ?? t("apiDocs.printerFallback", { id: String(pid) });

  /** `other` is a chosen printer that isn't among the choices; it is still shown. */
  const printerSelect = (
    value: string,
    onChange: (v: string) => void,
    selectId: string,
    { disabled = false, empty = t("apiDocs.noPrinter"), other = "" } = {},
  ) => (
    <select
      id={selectId}
      className={cn(nativeSelectClass, "w-full")}
      value={other || (isCovered(value) ? value : "")}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value)}
    >
      <option value="">{empty}</option>
      {covered.map((p) => (
        <option key={p.id} value={p.id}>
          {p.name}
        </option>
      ))}
      {other && (
        <option value={other}>
          {info?.printer_ids ? t("apiDocs.notOnKey", { name: printerName(other) }) : printerName(other)}
        </option>
      )}
    </select>
  );

  return (
    <div className="space-y-4 border-t border-border px-4 pt-4 pb-5">
      {op.description && (
        <div className="max-w-[75ch]">
          <Description text={op.description} />
        </div>
      )}
      <div className="flex flex-wrap gap-6">
        <div className="flex min-w-0 flex-[1_1_20rem] flex-col gap-2">
          {params.length > 0 && <h3 className="font-semibold">{t("apiDocs.parameters")}</h3>}
          {params.map((p) => {
            const key = `${p.in}:${p.name}`;
            const schema = resolve(p.schema, doc);
            const set = (v: string) => setValues((cur) => ({ ...cur, [key]: v }));
            const options = schema.enum ?? (schema.type === "boolean" ? [true, false] : null);
            return (
              <div key={key} className="flex flex-col gap-1">
                <label htmlFor={`${id}-${key}`} className="text-sm">
                  <code className="font-mono">{p.name}</code>{" "}
                  <span className="text-muted-foreground">
                    <Prose text={p.description ?? schema.description ?? ""} />
                    {p.required || p.in === "path" ? ` (${t("apiDocs.required")})` : ""}
                  </span>
                </label>
                {p.name === PRINTER ? (
                  printerSelect(values[key] ?? "", set, `${id}-${key}`)
                ) : options ? (
                  <select id={`${id}-${key}`} className={nativeSelectClass} value={values[key] ?? ""} onChange={(e) => set(e.target.value)}>
                    <option value="" />
                    {options.map((o) => (
                      <option key={String(o)} value={String(o)}>
                        {String(o)}
                      </option>
                    ))}
                  </select>
                ) : (
                  <Input
                    id={`${id}-${key}`}
                    className="font-mono"
                    inputMode={schema.type === "integer" ? "numeric" : undefined}
                    placeholder={schema.default === undefined || schema.default === null ? "" : String(schema.default)}
                    value={values[key] ?? ""}
                    onChange={(e) => set(e.target.value)}
                  />
                )}
              </div>
            );
          })}
          {bodyHasPrinter && (
            <div className="flex flex-col gap-1">
              <label htmlFor={`${id}-printer`} className="text-sm font-semibold">
                {t("apiDocs.printer")}
              </label>
              {printerSelect(String(bodyPrinter ?? ""), setPrinter, `${id}-printer`, {
                disabled: !jsonObject,
                empty: queueing && !info?.printer_ids ? t("apiDocs.anyPrinter") : t("apiDocs.noPrinter"),
                other: bodyPrinter !== null && !isCovered(bodyPrinter) ? String(bodyPrinter) : "",
              })}
            </div>
          )}
          {body?.kind === "json" && (
            <>
              <div className="flex items-center justify-between gap-2">
                <label htmlFor={`${id}-body`} className="font-semibold">
                  {t("apiDocs.body")}
                </label>
                <span className="text-sm text-muted-foreground">application/json</span>
              </div>
              <Textarea
                id={`${id}-body`}
                spellCheck={false}
                aria-invalid={json?.ok === false}
                className="max-h-96 min-h-40 font-mono text-[13px] md:text-[13px]"
                value={text}
                onChange={(e) => setText(e.target.value)}
              />
            </>
          )}
          {body && body.kind !== "json" && (
            <div className="flex flex-col gap-1">
              <label htmlFor={`${id}-file`} className="font-semibold">
                {t("apiDocs.file")}
              </label>
              <Input key={resets} id={`${id}-file`} type="file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
            </div>
          )}
          {stream ? (
            <p className="text-sm text-muted-foreground">{t("apiDocs.noSend")}</p>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                size="lg"
                className="w-26"
                disabled={reason !== null || sending}
                onClick={() => (asks ? setConfirming(true) : void send())}
              >
                {sending ? t("apiDocs.sending") : t("apiDocs.send")}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="lg"
                className="w-26"
                onClick={() => {
                  pending.current?.abort();
                  setValues({});
                  setText(seed);
                  setFile(null);
                  setResets((n) => n + 1);
                  setSent(null);
                }}
              >
                {t("apiDocs.reset")}
              </Button>
              <span className="text-sm text-muted-foreground">{reason}</span>
            </div>
          )}
        </div>
        {fields.length > 0 && (
          <div className="min-w-0 flex-[1_1_20rem] space-y-2">
            <h3 className="font-semibold">{t("apiDocs.fields")}</h3>
            {fieldList(common)}
            {more.length > 0 && (
              <details>
                <summary className="cursor-pointer text-primary">{t("apiDocs.moreFields")}</summary>
                {fieldList(more)}
              </details>
            )}
          </div>
        )}
      </div>
      <div className="flex flex-wrap gap-6">
        <div className="flex min-w-0 flex-[1_1_20rem] flex-col gap-2">
          <div className="flex items-center justify-between">
            <h3 className="font-semibold">{t("apiDocs.curl")}</h3>
            <Button type="button" variant="outline" size="sm" className="w-18" onClick={copy}>
              {copied ? t("apiDocs.copied") : t("apiDocs.copy")}
            </Button>
          </div>
          <pre
            tabIndex={0}
            className="rounded-lg border border-border bg-background px-3 py-2 font-mono text-[13px] whitespace-pre-wrap [overflow-wrap:anywhere]"
          >
            {curl}
          </pre>
          <h3 className="pt-2 font-semibold">{t("apiDocs.responses")}</h3>
          <dl>
            {Object.entries(op.responses ?? {}).map(([status, r]) => (
              <div key={status} className="grid grid-cols-[2.75rem_minmax(0,1fr)] gap-2.5 py-1">
                <dt className="font-mono font-semibold">{status}</dt>
                <dd className="min-w-0 break-words">
                  <Description text={r.description ?? ""} />
                </dd>
              </div>
            ))}
          </dl>
        </div>
        {!stream && <LiveResponse reply={reply} />}
      </div>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={t("apiDocs.confirmTitle", { method: op.method, path })}
        description={t(rule?.text ?? "apiDocs.confirm.delete", {
          printer: printerName(values[`path:${PRINTER}`]),
          path: values["query:rel_path"],
        })}
        confirmLabel={t("apiDocs.send")}
        destructive
        onConfirm={() => void send()}
      />
    </div>
  );
}

function Field({ name, schema, doc, required }: { name: string; schema: Schema; doc: OpenApi; required: boolean }) {
  const { t } = useTranslation();
  const s = resolve(schema, doc);
  const item = s.type === "array" ? resolve(s.items, doc) : s;
  const notes = [
    s.minimum !== undefined && s.maximum !== undefined
      ? t("apiDocs.range", { min: s.minimum, max: s.maximum })
      : s.minimum !== undefined
        ? t("apiDocs.atLeast", { min: s.minimum })
        : s.maximum !== undefined
          ? t("apiDocs.atMost", { max: s.maximum })
          : "",
    item.enum ? t("apiDocs.oneOf", { values: item.enum.join(", ") }) : "",
    s.default !== undefined && s.default !== null ? t("apiDocs.defaultValue", { value: JSON.stringify(s.default) }) : "",
    required ? t("apiDocs.required") : "",
  ].filter(Boolean);
  return (
    <div className="grid grid-cols-[minmax(0,8rem)_minmax(0,4.5rem)_minmax(0,1fr)] gap-2.5 py-1.5 text-sm">
      <dt className="font-mono [overflow-wrap:anywhere]">{name}</dt>
      <dd className="text-muted-foreground [overflow-wrap:anywhere]">{typeLabel(schema, doc)}</dd>
      <dd className="min-w-0 break-words">
        <Description text={s.description ?? ""} />
        {notes.length > 0 && <span className="text-muted-foreground"> ({notes.join(", ")})</span>}
      </dd>
    </div>
  );
}
