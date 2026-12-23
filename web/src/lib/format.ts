import { copy } from "@/lib/copy"

/** Relative age of a unix timestamp in seconds, e.g. "12 min ago". */
export function formatAgo(timestampSeconds: number | null): string {
  if (!timestampSeconds) return copy.time.never
  const minutes = Math.round((Date.now() / 1000 - timestampSeconds) / 60)
  if (minutes < 1) return copy.time.justNow
  if (minutes < 60) return copy.time.minutes(minutes)
  return copy.time.hours(Math.round(minutes / 60))
}
