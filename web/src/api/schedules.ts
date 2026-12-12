import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { ScheduleJob, ScheduleJobIn, ScheduleTimezone, SchedulesOut } from "@/api/types";

const KEY = ["admin", "schedules"] as const;

export function useSchedules(enabled = true) {
  return useQuery({
    queryKey: KEY,
    queryFn: () => api.get<SchedulesOut>("/admin/schedules"),
    refetchInterval: 30_000,
    enabled,
  });
}

export function useTimezones() {
  return useQuery({
    queryKey: [...KEY, "timezones"] as const,
    queryFn: () => api.get<string[]>("/admin/schedules/timezones"),
    staleTime: Infinity,
  });
}

export function useSaveTimezone() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (timezone: string) => api.put<ScheduleTimezone>("/admin/schedules/timezone", { timezone }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: KEY }),
  });
}

export function useSaveJob() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: ScheduleJobIn }) => api.put<ScheduleJob>(`/admin/schedules/jobs/${id}`, body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: KEY });
      // The jobs' retention and on/off live in these existing settings: refresh the old cards.
      for (const key of [["settings", "app"], ["settings", "archive_purge"], ["settings", "ops"], ["archives", "purge", "stats"]]) {
        void qc.invalidateQueries({ queryKey: key });
      }
    },
  });
}

export function useRunJob() {
  const qc = useQueryClient();
  return useMutation({
    // Backups keep their own run endpoint (and run log).
    mutationFn: (job: ScheduleJob) =>
      job.external ? api.post("/admin/backups/run") : api.post(`/admin/schedules/jobs/${job.id}/run`),
    onSuccess: () => void qc.invalidateQueries({ queryKey: KEY }),
  });
}
