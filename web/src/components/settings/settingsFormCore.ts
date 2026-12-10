import { createContext } from "react";

export interface SettingsFormEntry {
  section: string;
  count: number;
  save: () => unknown;
  discard: () => void;
}

export interface SettingsFormApi {
  /** Unsaved changes per section id. */
  counts: Record<string, number>;
  total: number;
  saving: boolean;
  saveAll: () => Promise<void>;
  discardAll: () => void;
  register: (id: string, entry: SettingsFormEntry) => void;
  unregister: (id: string) => void;
}

export const FormContext = createContext<SettingsFormApi | null>(null);
export const SectionContext = createContext<string>("general");
