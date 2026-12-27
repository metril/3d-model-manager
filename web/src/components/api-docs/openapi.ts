/** The bits of OpenAPI 3.1 the docs page reads, and helpers over them. */
export const API_BASE = "/api/ext/v2";

export interface Schema {
  $ref?: string;
  type?: string | string[];
  format?: string;
  description?: string;
  default?: unknown;
  enum?: unknown[];
  const?: unknown;
  minimum?: number;
  maximum?: number;
  items?: Schema;
  anyOf?: Schema[];
  oneOf?: Schema[];
  allOf?: Schema[];
  properties?: Record<string, Schema>;
  required?: string[];
  contentMediaType?: string;
}

export interface Parameter {
  name: string;
  in: "path" | "query" | "header" | "cookie";
  required?: boolean;
  description?: string;
  schema?: Schema;
}

interface Media {
  schema?: Schema;
  example?: unknown;
}

interface RawOperation {
  tags?: string[];
  summary?: string;
  description?: string;
  "x-scope"?: string;
  parameters?: Parameter[];
  requestBody?: { required?: boolean; content?: Record<string, Media> };
  responses?: Record<string, { description?: string; content?: Record<string, Media> }>;
}

export interface Operation extends RawOperation {
  method: string;
  /** Without the `/api/ext/v2` prefix. */
  path: string;
  scope: string;
}

export interface OpenApi {
  info: { version: string };
  tags?: { name: string; description?: string }[];
  paths: Record<string, Record<string, RawOperation>>;
  components?: { schemas?: Record<string, Schema> };
}

export interface Group {
  name: string;
  description: string;
  operations: Operation[];
}

const METHODS = ["get", "put", "post", "patch", "delete"];

export function groupsOf(doc: OpenApi): Group[] {
  const groups = new Map<string, Group>(
    (doc.tags ?? []).map((tag) => [tag.name, { name: tag.name, description: tag.description ?? "", operations: [] }]),
  );
  for (const [path, item] of Object.entries(doc.paths)) {
    for (const [method, op] of Object.entries(item)) {
      if (!METHODS.includes(method)) continue;
      const name = op.tags?.[0] ?? "";
      let group = groups.get(name);
      if (!group) groups.set(name, (group = { name, description: "", operations: [] }));
      group.operations.push({
        ...op,
        method: method.toUpperCase(),
        path: path.startsWith(API_BASE) ? path.slice(API_BASE.length) : path,
        scope: op["x-scope"] ?? "any",
      });
    }
  }
  return [...groups.values()].filter((g) => g.operations.length > 0);
}

/** Follows `$ref`, a one-item `allOf` and "X or null" down to the schema that says something. */
export function resolve(schema: Schema | undefined, doc: OpenApi, depth = 0): Schema {
  if (!schema || depth > 8) return {};
  const { $ref, anyOf, oneOf, allOf, ...own } = schema;
  let inner: Schema | undefined;
  if ($ref) inner = doc.components?.schemas?.[$ref.split("/").pop() ?? ""];
  else if (allOf?.length === 1) inner = allOf[0];
  else {
    const options = (anyOf ?? oneOf)?.filter((s) => s.type !== "null");
    if (options?.length === 1) inner = options[0];
    else if (options) return { ...own, type: options.map((s) => typeLabel(s, doc, depth + 1)) };
  }
  return inner ? { ...resolve(inner, doc, depth + 1), ...own } : schema;
}

export function isBinary(schema: Schema): boolean {
  return schema.format === "binary" || schema.contentMediaType === "application/octet-stream";
}

export function typeLabel(schema: Schema | undefined, doc: OpenApi, depth = 0): string {
  const s = resolve(schema, doc, depth);
  if (isBinary(s)) return "file";
  if (s.format === "date-time" || s.format === "date") return s.format;
  if (s.type === "array") return `${typeLabel(s.items, doc, depth + 1)}[]`;
  if (Array.isArray(s.type)) return s.type.filter((v) => v !== "null").join(" | ");
  return s.type ?? (s.properties ? "object" : s.enum ? "string" : "any");
}

export type Body =
  | { kind: "json"; schema: Schema; example: unknown }
  | { kind: "binary"; contentType: string; required: boolean }
  | { kind: "multipart"; field: string; required: boolean };

export function bodyOf(op: Operation, doc: OpenApi): Body | null {
  const content = op.requestBody?.content;
  if (!content) return null;
  const required = op.requestBody?.required ?? false;
  const json = content["application/json"];
  if (json) return { kind: "json", schema: resolve(json.schema, doc), example: json.example };
  const contentType = Object.keys(content)[0];
  if (!contentType) return null;
  if (contentType.startsWith("multipart/")) {
    const props = Object.entries(resolve(content[contentType].schema, doc).properties ?? {});
    const field = props.find(([, s]) => isBinary(resolve(s, doc)))?.[0] ?? "file";
    return { kind: "multipart", field, required };
  }
  return { kind: "binary", contentType, required };
}

export function isStream(op: Operation): boolean {
  return (
    op.path.endsWith("/camera/stream") ||
    Object.values(op.responses ?? {}).some((r) =>
      Object.keys(r.content ?? {}).some((type) => type.startsWith("multipart/x-mixed-replace")),
    )
  );
}

/** POSIX single quoting: safe for any text. */
export function shellQuote(value: string): string {
  return `'${value.replaceAll("'", `'\\''`)}'`;
}

export interface RequestDraft {
  method: string;
  url: string;
  headers: Record<string, string>;
  json?: string;
  /** Raw upload: the file's name. */
  file?: string;
  form?: { field: string; file: string };
}

/** The key is always the shell variable `$KEY`, double-quoted so it expands. */
export function buildCurl({ method, url, headers, json, file, form }: RequestDraft): string {
  const lines = [`curl ${method === "GET" ? "" : `-X ${method} `}${shellQuote(url)}`, `-H "X-API-Key: $KEY"`];
  for (const [name, value] of Object.entries(headers)) lines.push(`-H ${shellQuote(`${name}: ${value}`)}`);
  if (json !== undefined) lines.push(`${json.startsWith("@") ? "--data-raw" : "-d"} ${shellQuote(json)}`);
  if (file !== undefined) lines.push(`--data-binary ${shellQuote(`@${file}`)}`);
  if (form) lines.push(`-F ${shellQuote(`${form.field}=@"${form.file.replace(/["\\]/g, "\\$&")}"`)}`);
  return lines.join(" \\\n  ");
}
