import type { ArchiveOut, ArchiveVerdict } from "@/api/types";

/** A run's rating: the user's verdict, else the label an older run stored ("reject" is Bad). */
export function archiveRating(a: Pick<ArchiveOut, "user_verdict" | "run">): ArchiveVerdict | null {
  if (a.user_verdict) return a.user_verdict;
  const q = a.run?.quality;
  return q === "good" ? "good" : q === "reject" ? "bad" : null;
}

/** A result override someone set by hand, as opposed to the failure a Bad rating records. */
export function manualOverride(a: Pick<ArchiveOut, "user_verdict" | "result_override">): ArchiveOut["result_override"] {
  const o = a.result_override ?? null;
  return o != null && !(a.user_verdict === "bad" && o === "failed") ? o : null;
}
