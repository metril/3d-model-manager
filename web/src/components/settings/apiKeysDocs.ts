export interface Endpoint {
  method: string;
  path: string;
  scope: string;
  desc: string;
  body?: string;
  /** Extra request header. */
  header?: string;
}

export const ENDPOINTS: Endpoint[] = [
  { method: "GET", path: "/printers", scope: "read", desc: "List printers" },
  { method: "GET", path: "/printers/1/status", scope: "read", desc: "Live status" },
  { method: "POST", path: "/printers/1/pause", scope: "control", desc: "Pause the print" },
  { method: "POST", path: "/printers/1/resume", scope: "control", desc: "Resume the print" },
  { method: "POST", path: "/printers/1/stop", scope: "control", desc: "Stop the print" },
  {
    method: "POST",
    path: "/printers/1/control/temperature",
    scope: "control",
    desc: "Set a target (nozzle | bed | chamber). Also: fan, light, speed, home, airduct, clear-hms",
    body: '{"target":"bed","value":60}',
  },
  { method: "GET", path: "/queue", scope: "read", desc: "List the print queue" },
  { method: "POST", path: "/queue", scope: "queue", desc: "Add to the queue", body: '{"model_id":1}' },
  { method: "PATCH", path: "/queue/5", scope: "queue", desc: "Reorder an entry", body: '{"position":1}' },
  { method: "DELETE", path: "/queue/5", scope: "queue", desc: "Cancel / remove an entry" },
  { method: "POST", path: "/files/3/slice", scope: "queue", desc: "Start a slice-only job", body: '{"recipe_id":1}' },
  { method: "GET", path: "/slice-jobs/{id}", scope: "read", desc: "Follow a slice job" },
  { method: "POST", path: "/models", scope: "upload", desc: "Create a model", body: '{"name":"Benchy"}' },
  { method: "PUT", path: "/uploads?model_id=1&revision_id=1&rel_path=benchy.stl", scope: "upload", desc: "Upload a file (raw body)" },
  { method: "POST", path: "/imports", scope: "upload", desc: "Import from a gallery URL", body: '{"url":"https://www.printables.com/model/1"}' },
  { method: "GET", path: "/library/models", scope: "library", desc: "Search models (q, tag, category_id, mine, page, page_size)" },
  { method: "POST", path: "/library/models", scope: "library", desc: "Create a model you own", body: '{"name":"Benchy"}' },
  { method: "GET", path: "/library/models/1", scope: "library", desc: "Model details, current_version_id, editable" },
  { method: "PATCH", path: "/library/models/1", scope: "library", desc: "Change name, description, category, tags or metadata", body: '{"tags":["boat"]}' },
  { method: "GET", path: "/library/models/1/versions", scope: "library", desc: "List versions" },
  { method: "POST", path: "/library/models/1/versions", scope: "library", desc: "New version; replace_paths are left out, to be uploaded again", body: '{"base_version_id":1,"replace_paths":["benchy.stl"]}' },
  { method: "GET", path: "/library/versions/1", scope: "library", desc: "Files, design sources and conversion state" },
  { method: "PUT", path: "/library/versions/1/files?path=benchy.stl", scope: "library", desc: "Upload a new path (query: path) to the current version; never overwrites" },
  { method: "GET", path: "/library/files/3/content", scope: "library", desc: "Download a file (add -o to save it)" },
  { method: "GET", path: "/library/files/3/parts", scope: "library", desc: "Parts of a 3MF or STEP file" },
  { method: "GET", path: "/library/files/3/design-source", scope: "library", desc: "Design source details of a file" },
  { method: "PUT", path: "/library/files/3/design-source", scope: "library", desc: "Mark or update (the whole record); If-Match: \"v1\" to update, {\"marked\":false} unmarks", body: '{"tool":"FreeCAD","units":"mm"}', header: "If-None-Match: *" },
  { method: "GET", path: "/library/versions/1/assembly", scope: "library", desc: "The version's assembly and saved views" },
  { method: "PUT", path: "/library/versions/1/assembly", scope: "library", desc: "Set the whole assembly; If-Match: \"v1\" to update", body: '{"components":[{"id":"body","name":"Body","ref":{"path":"benchy.stl"}}]}', header: "If-None-Match: *" },
  { method: "GET", path: "/library/versions/1/assembly/image", scope: "library", desc: "PNG of the assembly (?view=<id> for exploded); 202 means retry" },
  { method: "GET", path: "/library/categories", scope: "library", desc: "List categories" },
  { method: "GET", path: "/library/tags", scope: "library", desc: "List tags" },
];

export function curlFor(e: Endpoint, origin: string): string {
  const parts = ["curl"];
  if (e.method !== "GET") parts.push(`-X ${e.method}`);
  parts.push(`-H "X-API-Key: $TDMM_KEY"`);
  if (e.header) parts.push(`-H '${e.header}'`);
  if (e.body) parts.push(`-H "Content-Type: application/json" -d '${e.body}'`);
  if (e.method === "PUT" && !e.body) parts.push("--data-binary @benchy.stl");
  parts.push(`"${origin}/api/ext/v2${e.path}"`);
  return parts.join(" ");
}
