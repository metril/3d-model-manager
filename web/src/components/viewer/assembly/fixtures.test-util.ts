import type { Assembly, AssemblyComponent } from "@/api/assemblies";

export function component(id: string, over: Partial<AssemblyComponent> = {}): AssemblyComponent {
  return {
    id,
    name: id,
    group: null,
    ref: { path: "a.3mf", part: id },
    status: "ok",
    file_id: 1,
    blob_hash: "h",
    format: "3mf",
    node: "p0000",
    bbox: [[0, 0, 0], [10, 20, 30]],
    ...over,
  };
}

export function assembly(over: Partial<Assembly> = {}): Assembly {
  return {
    version: 1,
    revision_id: 1,
    groups: [{ id: "body", name: "Body", parent: null }],
    components: [component("base", { group: "body" }), component("lid")],
    views: [
      {
        id: "build",
        name: "Build steps",
        moves: [
          { component: "base", direction: [1, 0, 0], distance: 80, step: 1 },
          { component: "lid", direction: [0, 0, 1], distance: 40, step: 2 },
        ],
      },
    ],
    ...over,
  };
}
