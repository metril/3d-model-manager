import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { putHardwareFile } from "@/api/hardware";
import { failure } from "@/lib/hardware";

export interface Sending {
  key: number;
  hardware: number;
  file: File;
  source: number | null;
  percent: number;
  error?: string;
}
let nextKey = 0;

/** The upload queue. Owned above the sheet, which unmounts its content while a form is open. */
export function useUploads() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [queue, setQueue] = useState<Sending[]>([]);

  async function send(items: Sending[]) {
    for (const item of items) {
      const set = (change: Partial<Sending>) => setQueue((q) => q.map((x) => (x.key === item.key ? { ...x, ...change } : x)));
      set({ error: undefined, percent: 0 });
      try {
        await putHardwareFile(item.hardware, item.file, item.source, (f) => set({ percent: Math.round(f * 100) }));
        await queryClient.invalidateQueries({ queryKey: ["hardware"] });
        setQueue((q) => q.filter((x) => x.key !== item.key));
      } catch (error) {
        set({ error: failure(error, t("hardwarePage.saveFailed")) });
      }
    }
  }

  return {
    queue,
    add(hardware: number, files: File[], source: number | null) {
      const items = files.map((file) => ({ key: nextKey++, hardware, file, source, percent: 0 }));
      setQueue((q) => [...q, ...items]);
      void send(items);
    },
    retry: (item: Sending) => void send([item]),
    dismiss: (key: number) => setQueue((q) => q.filter((x) => x.key !== key)),
  };
}
