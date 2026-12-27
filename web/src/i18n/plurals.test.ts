import { describe, expect, it } from "vitest";

import i18n from "@/i18n";

const vars = { name: "X", g: 5, percent: 50, done: 0, shown: 0, failed: 1, errors: "" };

describe("count wording", () => {
  it.each([
    ["apiKeys.printersCount", "0 printers", "1 printer", "2 printers"],
    ["projectDetail.bomItems", "0 BOM items", "1 BOM item", "2 BOM items"],
    ["projectDetail.attachmentCount", "0 attachments", "1 attachment", "2 attachments"],
    ["histStats.materialRow", "X — 5 g · 0 prints", "X — 5 g · 1 print", "X — 5 g · 2 prints"],
    ["settingsSpoolman.synced", "Synced 0 spools.", "Synced 1 spool.", "Synced 2 spools."],
    ["settingsSpoolman.syncedErrors", ", 0 errors", ", 1 error", ", 2 errors"],
    ["settings.server.relay.statusOk", "Connected. 0 messages published.", "Connected. 1 message published.", "Connected. 2 messages published."],
    ["archiveX.timelapse.frameCount", "0 frames", "1 frame", "2 frames"],
    ["archiveX.timelapse.layerCount", "0 layers", "1 layer", "2 layers"],
    ["printerOps.ams.restorePartial", "Restored 0 slots, 1 failed", "Restored 1 slot, 1 failed", "Restored 2 slots, 1 failed"],
    ["folderBrowser.shown", "0 of 0 files shown", "0 of 1 file shown", "0 of 2 files shown"],
    ["projectsPage.parts", "0/0 parts · 50%", "0/1 part · 50%", "0/2 parts · 50%"],
    ["projectDetail.progress", "50% · 0/0 parts printed", "50% · 0/1 part printed", "50% · 0/2 parts printed"],
    ["projectDetail.acquired", "0/0 items acquired", "0/1 item acquired", "0/2 items acquired"],
    ["mdCombine.created", "Created X (0 objects)", "Created X (1 object)", "Created X (2 objects)"],
    ["histStats.modelsAdded", "models added", "model added", "models added"],
    ["histStats.printsLogged", "prints logged", "print logged", "prints logged"],
    ["schedules.hourCount", "0 hours", "1 hour", "2 hours"],
    ["schedules.dayCount", "0 days", "1 day", "2 days"],
  ])("%s", (key, ...expected) => {
    expect([0, 1, 2].map((count) => i18n.t(key, { ...vars, count }))).toEqual(expected);
  });
});
