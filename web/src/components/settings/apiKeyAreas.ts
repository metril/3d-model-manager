import type { ApiKeyScope } from "@/api/apiKeys";

export type McpArea = Extract<ApiKeyScope, "profiles" | "inventory" | "slice" | "files">;

/** The areas the key dialog offers beside "library": add one when its MCP tools exist. */
export const MCP_AREAS: McpArea[] = ["profiles", "inventory", "slice", "files"];

/** The words for an area, the same for keys and for connected tools. */
export function areaLabelKey(scope: McpArea | "library"): string {
  return scope === "library" ? "apiKeys.scope.library.label" : `apiKeys.area.${scope}`;
}
