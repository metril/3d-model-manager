export interface GuideSearch {
  /** A step id. */
  step?: string;
}

export function parseGuideSearch(search: Record<string, unknown>): GuideSearch {
  return { step: typeof search.step === "string" ? search.step : undefined };
}
