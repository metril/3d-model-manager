/**
 * Print history (backend/app/schemas/prints.py, Branch 5 Task 1): a
 * user-entered log of print attempts, distinct from the print queue's
 * "models to print" worklist (`queue.ts`) and print-jobs' live
 * send-to-printer telemetry (`printers.ts`, M4). Mirrors `queue.ts`'s hook
 * conventions -- `useQuery`/`useMutation` + `queryClient.invalidateQueries`.
 *
 * Every mutation refreshes all run-derived data (`invalidateRunData`): the model
 * detail's `print_count`/`last_printed_at` are server-computed over these rows.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import { invalidateRunData } from "@/api/invalidate";
import type { PrintCreateIn, PrintEntry, PrintPatchIn } from "@/api/types";

function printsQueryKey(modelId: number) {
  return ["prints", modelId] as const;
}

/** A model's print log, reverse-chronological (server order). */
export function usePrints(modelId: number) {
  return useQuery({
    queryKey: printsQueryKey(modelId),
    queryFn: () => api.get<PrintEntry[]>(`/models/${modelId}/prints`),
  });
}

export function useLogPrint(modelId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: PrintCreateIn) => api.post<PrintEntry>(`/models/${modelId}/prints`, payload),
    onSuccess: () => invalidateRunData(queryClient),
  });
}

export function usePatchPrint() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, patch }: { id: number; patch: PrintPatchIn }) =>
      api.patch<PrintEntry>(`/prints/${id}`, patch),
    onSuccess: () => invalidateRunData(queryClient),
  });
}

export function useDeletePrint() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.delete<void>(`/prints/${id}`),
    onSuccess: () => invalidateRunData(queryClient),
  });
}
