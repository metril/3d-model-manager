/**
 * Singleton SSE connection for the app (Task 8 decision): one `EventSource`
 * created here, in the authenticated layout (`AppShell`), exposing a
 * `subscribe` API for pages that care about specific jobs (the upload
 * queue), and centrally invalidating model queries whenever a job
 * completes so Files/Revisions tabs pick up newly-stored files without a
 * manual refresh.
 */
import { useEffect, useMemo, useRef, type ReactNode } from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { api } from "@/api/client";
import { guideCommentsChanged } from "@/api/guideComments";
import { hardwareChanged, outlineKey, progressKey, warningsKey } from "@/api/guides";
import type { AppEvent } from "@/api/types";
import i18n from "@/i18n";
import { goToModel } from "@/components/orcaslicer/orcaslicerNav";
import { EventsContext, type EventsContextValue, type Listener } from "@/hooks/eventsContext";
import { LIST as IMPORT_LIST, one as importKey, rowsKey as importRowsKey } from "@/api/hardwareImports";
import type { HardwareImport, HardwareImportUpdatedEvent } from "@/api/types";

// Minimum time between session probes triggered by `onerror` (below) --
// a real network blip can fire `onerror` repeatedly as the browser retries
// the connection, and there's no reason to hammer `/auth/me` for each one.
const ERROR_PROBE_THROTTLE_MS = 5000;

// A CLOSED EventSource (e.g. the server answered the reconnect with a non-200)
// never retries by itself, so we recreate it with exponential backoff.
// EventSource.CLOSED (a literal, so test doubles without statics behave).
const ES_CLOSED = 2;
export const RECONNECT_BASE_MS = 1000;
export const RECONNECT_MAX_MS = 30_000;

/** Progress is written into what is on screen: an import of 50,000 rows says so
 * hundreds of times. Only a new state is read again. */
function importMoved(queryClient: QueryClient, event: HardwareImportUpdatedEvent) {
  const { id, state, done, total } = event;
  const old = queryClient.getQueryData<HardwareImport>(importKey(id));
  const moved = (row: HardwareImport) => (row.id === id && row.state === state ? { ...row, done, total } : row);
  queryClient.setQueryData<HardwareImport[]>(IMPORT_LIST, (list) => list?.map(moved));
  if (old?.state === state) {
    queryClient.setQueryData<HardwareImport>(importKey(id), moved(old));
    return;
  }
  void queryClient.invalidateQueries({ queryKey: importKey(id) });
  void queryClient.invalidateQueries({ queryKey: IMPORT_LIST });
  void queryClient.invalidateQueries({ queryKey: importRowsKey(id) });
  // The library says which packs are added here.
  if (state === "done" || state === "undone") void queryClient.invalidateQueries({ queryKey: ["hardware-packs"] });
}

/** Everything the stream keeps fresh; refetched after a re-open. */
const RESYNC_KEYS = [
  "queue", "jobs", "models", "printers", "print-jobs",
  "archives", "spools", "imports", "scan", "revisions", "slice-job", "orcaslicer", "guide-progress", "guide-comments",
  "guide-warnings", "hardware", "guide-build",
  "hardware-stock", "projects", "assembly-holes", "hardware-imports", "hardware-import-rows",
];

export function EventsProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const listenersRef = useRef(new Set<Listener>());
  const lastErrorProbeRef = useRef(0);
  const sourceRef = useRef<EventSource | null>(null);
  const retryTimerRef = useRef<number | null>(null);
  const attemptsRef = useRef(0);

  useEffect(() => {
    let disposed = false;
    let opened = false;

    function connect() {
      if (disposed) return;
      const source = new EventSource("/api/events");
      sourceRef.current = source;

      // A re-open (not the first) means events may have been lost while the
      // connection was down -- refetch everything the stream keeps fresh.
      source.onopen = () => {
        attemptsRef.current = 0;
        // The first open may race a `session_started` fired before we subscribed.
        void queryClient.invalidateQueries({ queryKey: ["orcaslicer", "session"] });
        if (!opened) {
          opened = true;
          return;
        }
        for (const key of RESYNC_KEYS) {
          void queryClient.invalidateQueries({ queryKey: [key] });
        }
      };

      source.onmessage = (event: MessageEvent<string>) => {
        let parsed: AppEvent;
        try {
          parsed = JSON.parse(event.data) as AppEvent;
        } catch {
          return;
        }

        // Coarse print-job transitions (M4 Task 8): the high-frequency
        // telemetry (percent/layer/temps) is NOT delivered here -- it's
        // polled from `usePrinterStatus`. This event only means "go refetch
        // the job list / printer status", so it's a plain invalidation with
        // no listener fan-out.
        if (parsed.type === "print_job.updated") {
          void queryClient.invalidateQueries({ queryKey: ["guide-build"] });
          void queryClient.invalidateQueries({ queryKey: ["print-jobs"] });
          // `["printers"]` prefix-matches `["printers", "overview"]` under
          // react-query's default partial matching -- the overview (which
          // embeds each printer's active job + recent runs, P3 Task 3) is
          // already covered by this one invalidation.
          void queryClient.invalidateQueries({ queryKey: ["printers"] }); // status polled separately
          void queryClient.invalidateQueries({ queryKey: ["queue"] });
          void queryClient.invalidateQueries({ queryKey: ["archives"] });
          void queryClient.invalidateQueries({ queryKey: ["spools"] });
          return;
        }

        // A slice (queue entry or standalone job) changed state: refresh the
        // queue and the followed job; a finished one also adds a file.
        if (parsed.type === "slice.updated") {
          void queryClient.invalidateQueries({ queryKey: ["guide-build"] });
          void queryClient.invalidateQueries({ queryKey: ["queue"] });
          if (parsed.slice_job_id) {
            void queryClient.invalidateQueries({ queryKey: ["slice-job", parsed.slice_job_id] });
          }
          if (parsed.state === "done") {
            void queryClient.invalidateQueries({ queryKey: ["models"] });
            void queryClient.invalidateQueries({ queryKey: ["revisions"] });
          }
          return;
        }

        if (parsed.type === "orcaslicer.file_returned") {
          const slug = parsed.model_slug;
          void queryClient.invalidateQueries({ queryKey: ["models", "detail", slug] });
          if (parsed.sliced) void queryClient.invalidateQueries({ queryKey: ["models", "list"] });
          if (parsed.source === "print") return; // a print waits in the review inbox: no "returned" toast
          toast(i18n.t("orcaslicer.returned", { name: parsed.name }), {
            action: {
              label: i18n.t("orcaslicer.viewModel"),
              onClick: () => {
                goToModel(slug);
              },
            },
          });
          return;
        }

        if (parsed.type === "orcaslicer.session_started" || parsed.type === "orcaslicer.session_updated") {
          void queryClient.invalidateQueries({ queryKey: ["orcaslicer", "session"] });
          return;
        }

        if (parsed.type === "orcaslicer.printers_changed") {
          void queryClient.invalidateQueries({ queryKey: ["orcaslicer", "printers"] });
          void queryClient.invalidateQueries({ queryKey: ["orcaslicer", "connection"] });
          void queryClient.invalidateQueries({ queryKey: ["printers"] });
          return;
        }

        // Ticks made on another device. While ours are still saving, their own
        // settling refetches.
        if (parsed.type === "guide_progress.updated") {
          const key = progressKey(parsed.revision_id);
          void queryClient.invalidateQueries({ queryKey: ["guide-build"], predicate: (q) => q.queryKey[2] === parsed.revision_id });
          if (!queryClient.isMutating({ mutationKey: key })) void queryClient.invalidateQueries({ queryKey: key });
          return;
        }

        if (parsed.type === "guide.comments_changed") {
          void guideCommentsChanged(queryClient, parsed);
          return;
        }

        if (parsed.type === "guide.warnings_counted") {
          void queryClient.invalidateQueries({ queryKey: outlineKey(parsed.revision_id) });
          void queryClient.resetQueries({ queryKey: warningsKey(parsed.revision_id) });
          return;
        }

        if (parsed.type === "assembly.holes") {
          void queryClient.invalidateQueries({ queryKey: ["assembly-holes", parsed.revision_id] });
          return;
        }

        if (parsed.type === "hardware.updated") {
          void hardwareChanged(queryClient, parsed.ids);
          void queryClient.invalidateQueries({ queryKey: ["guide-build"] });
          // Open searches: those on screen are read again, the rest when opened.
          void queryClient.invalidateQueries({ queryKey: ["hardware"] });
          return;
        }

        if (parsed.type === "hardware_import.updated") {
          importMoved(queryClient, parsed);
          return;
        }

        if (parsed.type === "hardware_stock.updated") {
          // Anyone's: projects show their owner's stock. "hardware" has one's own counts.
          for (const key of ["hardware-stock", "hardware", "guide-build", "projects"]) {
            void queryClient.invalidateQueries({ queryKey: [key] });
          }
          return;
        }

        if (parsed.type === "guide_build.updated" || parsed.type === "plate_parts.read") {
          void queryClient.invalidateQueries({ queryKey: ["guide-build", parsed.model_id] });
          return;
        }

        if (parsed.type === "queue.updated") {
          for (const id of parsed.model_ids) void queryClient.invalidateQueries({ queryKey: ["guide-build", id] });
          return;
        }

        if (parsed.type !== "job.updated") return;

        // The Jobs page (Task 9) lists every job type, live -- refresh it on
        // every transition (queued/running/done/failed/dead), not just the
        // terminal ones the models/revisions invalidation below cares about.
        void queryClient.invalidateQueries({ queryKey: ["jobs"] });

        if (parsed.state === "done" || parsed.state === "failed") {
          void queryClient.invalidateQueries({ queryKey: ["models"] });
          void queryClient.invalidateQueries({ queryKey: ["revisions"] });
        }

        // The scanner reuses this same `job.updated` shape for its progress
        // (Task 5 brief: "no new SSE event type"), with `job_type:
        // "scan_library"` on every state transition (queued/running/done/
        // failed/skipped) -- refresh the Scan report live for all of them,
        // not just the terminal ones above.
        if (parsed.job_type === "scan_library") {
          void queryClient.invalidateQueries({ queryKey: ["scan"] });
        }

        // Gallery imports reuse the job.updated shape (M5; no new SSE type) with
        // job_type: "import_from_url" -- refresh the import poll + the gallery so
        // a finished import's model appears without a manual reload.
        if (parsed.job_type === "import_from_url") {
          void queryClient.invalidateQueries({ queryKey: ["imports"] });
          void queryClient.invalidateQueries({ queryKey: ["models"] });
        }

        for (const listener of listenersRef.current) listener(parsed);
      };

      source.onerror = () => {
        // The browser retries a dropped `EventSource` connection forever and
        // silently -- `onerror` carries no status code, so an expired session
        // (the backend 401ing the reconnect) looks identical to a transient
        // network blip. Probing an authenticated endpoint directly is the
        // only way to tell: `api.get`'s 401 handler (client.ts) redirects to
        // /login itself, which is what actually ends the infinite reconnect
        // loop for a real expired session.
        if (source.readyState === ES_CLOSED && !disposed && retryTimerRef.current === null) {
          const delay = Math.min(RECONNECT_BASE_MS * 2 ** attemptsRef.current, RECONNECT_MAX_MS);
          attemptsRef.current += 1;
          source.close();
          retryTimerRef.current = window.setTimeout(() => {
            retryTimerRef.current = null;
            connect();
          }, delay);
        }
        const now = Date.now();
        if (now - lastErrorProbeRef.current < ERROR_PROBE_THROTTLE_MS) return;
        lastErrorProbeRef.current = now;
        void api.get("/auth/me").catch(() => {});
      };
    }

    connect();

    return () => {
      disposed = true;
      if (retryTimerRef.current !== null) window.clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
      sourceRef.current?.close();
      sourceRef.current = null;
    };
  }, [queryClient]);

  const value = useMemo<EventsContextValue>(
    () => ({
      subscribe: (listener) => {
        listenersRef.current.add(listener);
        return () => {
          listenersRef.current.delete(listener);
        };
      },
    }),
    [],
  );

  return <EventsContext.Provider value={value}>{children}</EventsContext.Provider>;
}
