import type { Paper } from "@/lib/api"
import { LAST_SEEN_KEY } from "@/lib/constants"

/** Previous visit timestamp (seconds); also records the current one for the next visit. */
export function readPreviousVisit(): number {
  try {
    const previous = Number(localStorage.getItem(LAST_SEEN_KEY) ?? 0)
    localStorage.setItem(LAST_SEEN_KEY, String(Date.now() / 1000))
    return previous
  } catch {
    return 0
  }
}

/** True for papers fetched since the previous visit. */
export function isNewPaper(paper: Paper, previousVisit: number): boolean {
  return previousVisit > 0 && (paper.fetched_at ?? 0) > previousVisit
}
