/**
 * Upload queue + job tracking behind `UploadDropzone` and the file explorer's inline
 * upload rows: parallel PUTs with throttled progress, the SSE terminal-event race
 * (see `TerminalEventMap`), a polling fallback, per-item cancel/retry/duplicate
 * handling and a beforeunload guard. UI-free.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { api } from "@/api/client";
import type { JobOut } from "@/api/types";
import { DuplicateUploadError, UploadAbortedError, uploadFile } from "@/api/upload";
import type { QueueItem } from "@/components/upload/UploadQueueItem";
import { useEvents } from "@/hooks/eventsContext";
import type { DroppedFile } from "@/lib/droppedFiles";
import { randomId } from "@/lib/randomId";

/** Where a batch's files land. Resolved lazily via `resolveTarget` so one hook serves both
 * the upload page (which may create a model on the first batch) and the explorer (whose
 * target -- the current revision -- is known upfront). */
export interface UploadTarget {
  modelId: number;
  revisionId: number;
}

/** Thin wrapper around a `Map<string, "done" | "failed">` -- a dedicated class rather than a
 * bare `Map` so tests can spy on `.delete` to verify the eviction fires. */
export class TerminalEventMap {
  /** Orphan records (an event whose upload never claims it) are evicted oldest-first past this size. */
  static readonly MAX_ENTRIES = 500;
  private readonly entries = new Map<string, "done" | "failed">();

  get size(): number {
    return this.entries.size;
  }

  get(jobId: string): "done" | "failed" | undefined {
    return this.entries.get(jobId);
  }

  set(jobId: string, state: "done" | "failed"): void {
    this.entries.delete(jobId);
    this.entries.set(jobId, state);
    while (this.entries.size > TerminalEventMap.MAX_ENTRIES) {
      const oldest = this.entries.keys().next().value;
      if (oldest === undefined) break;
      this.entries.delete(oldest);
    }
  }

  delete(jobId: string): void {
    this.entries.delete(jobId);
  }
}

/** Prefixes a dropped/picked relative path with a destination folder ("" = revision root). */
function withPrefix(prefix: string | undefined, relPath: string): string {
  const p = (prefix ?? "").split("/").filter(Boolean).join("/");
  return p ? `${p}/${relPath}` : relPath;
}

/** Parallel uploads per batch. */
const UPLOAD_CONCURRENCY = 3;
const PROGRESS_THROTTLE_MS = 100;
/** No SSE terminal event this long after the PUT -> fall back to polling the job. */
const PROCESSING_POLL_AFTER_MS = 60_000;
const PROCESSING_POLL_EVERY_MS = 10_000;

function toQueueItems(files: DroppedFile[], prefix?: string): QueueItem[] {
  return files.map((entry) => ({
    id: randomId(),
    file: entry.file,
    relPath: withPrefix(prefix, entry.relPath),
    size: entry.file.size,
    progress: 0,
    status: "pending",
  }));
}

export interface UseUploadQueueOptions {
  /** Resolves the target for the CURRENT batch; called once per start, not per file.
   * `null` silently aborts the batch. */
  resolveTarget: () => Promise<UploadTarget | null>;
  /** Invoked once after a run settles (not per file). */
  onUploadComplete?: () => void;
  /** Mirrors the internal `isUploading` state to the caller. */
  onUploadingChange?: (isUploading: boolean) => void;
  /** Folder every added file lands in unless `addFiles` is given its own. */
  relPathPrefix?: string;
  /** Start uploading as soon as files are added (and keep draining files added mid-run). */
  autoStart?: boolean;
}

export interface UploadQueue {
  queue: QueueItem[];
  isUploading: boolean;
  pendingCount: number;
  /** Adds files; `prefix` overrides `relPathPrefix` (e.g. a drop straight onto a folder). */
  addFiles: (files: DroppedFile[], prefix?: string) => void;
  addPicked: (list: FileList | null, prefix?: string) => void;
  start: () => Promise<void>;
  cancelAll: () => void;
  updateItem: (id: string, patch: Partial<QueueItem>) => void;
  removeItem: (id: string) => void;
  uploadAnyway: (item: QueueItem) => void;
  retry: (item: QueueItem) => void;
  cancelItem: (item: QueueItem) => void;
}

export function useUploadQueue({
  resolveTarget,
  onUploadComplete,
  onUploadingChange,
  relPathPrefix,
  autoStart = false,
}: UseUploadQueueOptions): UploadQueue {
  const { t } = useTranslation();
  const [queue, setQueue] = useState<QueueItem[]>([]);
  // The batch loop reads the queue through this ref, so items added or edited while it
  // runs are seen instead of a stale snapshot.
  const queueRef = useRef(queue);
  useEffect(() => {
    queueRef.current = queue;
  });
  const [isUploading, setIsUploading] = useState(false);
  const events = useEvents();
  // The upload's PUT response (carrying `jobId`) and its `job.updated` SSE event race
  // independently: record every terminal event so the jobId lookup survives either order.
  const seenTerminal = useRef(new TerminalEventMap());
  // Remembered so a later single-item retry knows where to PUT the file.
  const targetRef = useRef<UploadTarget | null>(null);
  // Claimed synchronously so a double-click can't start two batches.
  const inFlightRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  const itemAborts = useRef(new Map<string, AbortController>());
  const canceledItems = useRef(new Set<string>());
  const lastProgress = useRef(new Map<string, number>());
  // Uploads currently running (batch workers + single retries).
  const activeRuns = useRef(0);
  const mounted = useRef(true);
  const callbacks = useRef({ onUploadComplete, onUploadingChange, resolveTarget, autoStart });
  useEffect(() => {
    callbacks.current = { onUploadComplete, onUploadingChange, resolveTarget, autoStart };
  });

  // Warn before the tab closes mid-upload.
  useEffect(() => {
    if (!isUploading) return;
    const handler = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [isUploading]);

  useEffect(() => {
    mounted.current = true;
    const aborts = itemAborts.current;
    return () => {
      mounted.current = false;
      abortRef.current?.abort();
      for (const c of aborts.values()) c.abort();
    };
  }, []);

  const applyTerminal = useCallback(
    (jobId: string, terminalState: "done" | "failed") => {
      // The eviction decision has to be made inside the updater, off whatever `prev` React hands it.
      setQueue((prev) => {
        const matchIndex = prev.findIndex((item) => item.jobId === jobId);
        if (matchIndex === -1) {
          // The event raced ahead of the PUT response attaching this jobId: keep the record so
          // the post-await consultation can still find it.
          seenTerminal.current.set(jobId, terminalState);
          return prev;
        }
        seenTerminal.current.delete(jobId);
        return prev.map((item, index) => {
          if (index !== matchIndex) return item;
          return terminalState === "done"
            ? { ...item, status: "stored" }
            : { ...item, status: "failed", error: t("upload.processingFailed") };
        });
      });
    },
    [t],
  );

  useEffect(() => {
    return events.subscribe((event) => {
      if (event.state !== "done" && event.state !== "failed") return;
      applyTerminal(event.job_id, event.state);
    });
  }, [events, applyTerminal]);

  /** Fallback when the SSE terminal event never arrives: poll the job list until it settles. */
  const watchProcessing = useCallback(
    (itemId: string, jobId: string) => {
      void (async () => {
        await new Promise((r) => setTimeout(r, PROCESSING_POLL_AFTER_MS));
        for (;;) {
          if (!mounted.current) return;
          const cur = queueRef.current.find((i) => i.id === itemId);
          if (!cur || cur.status !== "processing" || cur.jobId !== jobId) return;
          try {
            const jobs = await api.get<JobOut[]>("/jobs?limit=200");
            const job = jobs.find((j) => j.id === jobId);
            if (job && (job.state === "done" || job.state === "failed")) {
              applyTerminal(jobId, job.state);
              return;
            }
          } catch {
            /* transient: keep polling */
          }
          await new Promise((r) => setTimeout(r, PROCESSING_POLL_EVERY_MS));
        }
      })();
    },
    [applyTerminal],
  );

  const updateItem = useCallback((id: string, patch: Partial<QueueItem>) => {
    setQueue((prev) => prev.map((item) => (item.id === id ? { ...item, ...patch } : item)));
  }, []);

  const removeItem = useCallback((id: string) => {
    setQueue((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const beginRun = useCallback(() => {
    if (activeRuns.current++ === 0) {
      setIsUploading(true);
      callbacks.current.onUploadingChange?.(true);
    }
  }, []);
  const endRun = useCallback(() => {
    if (--activeRuns.current === 0) {
      if (mounted.current) setIsUploading(false);
      callbacks.current.onUploadingChange?.(false);
      callbacks.current.onUploadComplete?.();
    }
  }, []);

  /** Uploads one queue item against `target`, updating its status as it goes. Shared by the
   * batch workers and the single-item retries. */
  const uploadOne = useCallback(
    async (item: QueueItem, target: UploadTarget, opts: { allowDuplicate?: boolean; batchSignal?: AbortSignal } = {}) => {
      const ic = new AbortController();
      itemAborts.current.set(item.id, ic);
      canceledItems.current.delete(item.id);
      const onBatchAbort = () => ic.abort();
      opts.batchSignal?.addEventListener("abort", onBatchAbort, { once: true });
      updateItem(item.id, { status: "uploading", progress: 0, error: undefined, duplicate: undefined });
      try {
        const result = await uploadFile(
          {
            modelId: target.modelId,
            revisionId: target.revisionId,
            relPath: item.relPath,
            file: item.file,
            ...(opts.allowDuplicate ? { allowDuplicate: true } : {}),
          },
          {
            // Throttled: XHR progress can fire far faster than React should re-render.
            onProgress: (loaded, total) => {
              const now = Date.now();
              if (loaded < total && now - (lastProgress.current.get(item.id) ?? 0) < PROGRESS_THROTTLE_MS) return;
              lastProgress.current.set(item.id, now);
              updateItem(item.id, { progress: total > 0 ? Math.round((loaded / total) * 100) : 0 });
            },
            signal: ic.signal,
          },
        );
        updateItem(item.id, { status: "processing", progress: 100, jobId: result.job_id });
        const terminal = seenTerminal.current.get(result.job_id);
        if (terminal) {
          seenTerminal.current.delete(result.job_id);
          if (terminal === "done") {
            updateItem(item.id, { status: "stored" });
          } else {
            updateItem(item.id, { status: "failed", error: t("upload.processingFailed") });
          }
        } else {
          watchProcessing(item.id, result.job_id);
        }
      } catch (error) {
        if (error instanceof UploadAbortedError) {
          // A per-item cancel parks the item as failed (retryable); a whole-batch cancel returns it to pending.
          if (canceledItems.current.has(item.id)) {
            updateItem(item.id, { status: "failed", progress: 0, error: t("upload.canceled") });
          } else {
            updateItem(item.id, { status: "pending", progress: 0 });
          }
          return;
        }
        if (error instanceof DuplicateUploadError) {
          updateItem(item.id, {
            status: "duplicate",
            duplicate: { existing: error.existing, suggestedName: error.suggestedName },
          });
          return;
        }
        updateItem(item.id, {
          status: "failed",
          error: error instanceof Error ? error.message : t("upload.failed"),
        });
      } finally {
        opts.batchSignal?.removeEventListener("abort", onBatchAbort);
        itemAborts.current.delete(item.id);
        lastProgress.current.delete(item.id);
      }
    },
    [t, updateItem, watchProcessing],
  );

  const start = useCallback(async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    try {
      const target = await callbacks.current.resolveTarget();
      if (!target) return;
      targetRef.current = target;
      const controller = new AbortController();
      abortRef.current = controller;
      beginRun();
      try {
        const claimed = new Set<string>();
        const worker = async () => {
          for (;;) {
            if (controller.signal.aborted) return;
            const next = queueRef.current.find((i) => i.status === "pending" && !claimed.has(i.id));
            if (!next) return;
            claimed.add(next.id);
            await uploadOne(next, target, { batchSignal: controller.signal });
          }
        };
        do {
          await Promise.all(Array.from({ length: UPLOAD_CONCURRENCY }, worker));
          // Auto-start mode keeps draining files added after the workers went idle.
        } while (
          callbacks.current.autoStart &&
          !controller.signal.aborted &&
          queueRef.current.some((i) => i.status === "pending" && !claimed.has(i.id))
        );
      } finally {
        endRun();
      }
    } finally {
      inFlightRef.current = false;
    }
  }, [beginRun, endRun, uploadOne]);

  const addFiles = useCallback(
    (files: DroppedFile[], prefix?: string) => {
      if (files.length === 0) return;
      const items = toQueueItems(files, prefix ?? relPathPrefix);
      // Update the ref synchronously so an immediate `start()` sees the new items.
      queueRef.current = [...queueRef.current, ...items];
      setQueue((prev) => [...prev, ...items]);
      if (callbacks.current.autoStart) void start();
    },
    [relPathPrefix, start],
  );

  const addPicked = useCallback(
    (list: FileList | null, prefix?: string) => {
      const files = Array.from(list ?? []).map((file) => ({ file, relPath: file.webkitRelativePath || file.name }));
      addFiles(files, prefix);
    },
    [addFiles],
  );

  /** Re-runs one item outside the batch (same busy state + completion callback). */
  const runSingle = useCallback(
    (item: QueueItem, allowDuplicate: boolean) => {
      const target = targetRef.current;
      if (!target) return;
      beginRun();
      void uploadOne(item, target, { allowDuplicate }).finally(endRun);
    },
    [beginRun, endRun, uploadOne],
  );

  const uploadAnyway = useCallback((item: QueueItem) => runSingle(item, true), [runSingle]);
  const retry = useCallback((item: QueueItem) => runSingle(item, false), [runSingle]);

  /** Aborts the batch controller and every run actually in flight. */
  const cancelAll = useCallback(() => {
    abortRef.current?.abort();
    for (const c of itemAborts.current.values()) c.abort();
  }, []);

  const cancelItem = useCallback((item: QueueItem) => {
    canceledItems.current.add(item.id);
    itemAborts.current.get(item.id)?.abort();
  }, []);

  const pendingCount = queue.filter((item) => item.status === "pending").length;

  return { queue, isUploading, pendingCount, addFiles, addPicked, start, cancelAll, updateItem, removeItem, uploadAnyway, retry, cancelItem };
}
