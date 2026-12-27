import type { ApiKeyScope } from "@/api/apiKeys";

export type McpArea = Extract<ApiKeyScope, "profiles" | "inventory" | "slice" | "files">;

/** The areas the key dialog offers beside "library": add one when its MCP tools exist. */
export const MCP_AREAS: McpArea[] = ["profiles", "inventory", "slice", "files"];
