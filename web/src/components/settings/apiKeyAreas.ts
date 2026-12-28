/** The one list of key scopes: their order and their words, wherever they are shown. */
import type { ApiKeyScope } from "@/api/apiKeys";

export type McpArea = Extract<ApiKeyScope, "profiles" | "inventory" | "slice" | "files">;

/** The areas the key dialog offers beside "library": add one when its MCP tools exist. */
export const MCP_AREAS: McpArea[] = ["inventory", "profiles", "slice", "files"];

export const MODEL_SCOPES: ApiKeyScope[] = ["library", ...MCP_AREAS];
/** Over REST only. */
export const PRINTER_SCOPES: ApiKeyScope[] = ["read", "control", "queue", "upload"];
export const ALL_SCOPES: ApiKeyScope[] = [...MODEL_SCOPES, ...PRINTER_SCOPES];

export const scopeNameKey = (scope: ApiKeyScope) => `apiKeys.scope.${scope}.label`;
export const scopeHintKey = (scope: ApiKeyScope) => `apiKeys.scope.${scope}.hint`;

/** In the order they are always shown; one this build doesn't know goes last. */
export function inScopeOrder<T extends string>(scopes: T[]): T[] {
  const at = (s: string) => (ALL_SCOPES as string[]).indexOf(s) >>> 0;
  return [...scopes].sort((a, b) => at(a) - at(b));
}
