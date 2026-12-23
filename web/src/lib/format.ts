import { copy } from "@/lib/copy"

/** Relative age of a unix timestamp in seconds, e.g. "12 min ago". */
export function formatAgo(timestampSeconds: number | null): string {
  if (!timestampSeconds) return copy.time.never
  const minutes = Math.round((Date.now() / 1000 - timestampSeconds) / 60)
  if (minutes < 1) return copy.time.justNow
  if (minutes < 60) return copy.time.minutes(minutes)
  return copy.time.hours(Math.round(minutes / 60))
}

const DAY_FORMAT = new Intl.DateTimeFormat(undefined, {
  weekday: "short",
  year: "numeric",
  month: "short",
  day: "numeric",
  timeZone: "UTC",
})

function localDateKey(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, "0")
  const day = String(date.getDate()).padStart(2, "0")
  return String(date.getFullYear()) + "-" + month + "-" + day
}

/** Divider heading for a publication day, e.g. "Today · Tue, Dec 22, 2026". */
export function formatDayLabel(isoDate: string): string {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(isoDate)) return copy.timeline.undated
  const formatted = DAY_FORMAT.format(new Date(isoDate + "T00:00:00Z"))
  const now = new Date()
  const yesterday = new Date(now.getTime() - 86_400_000)
  if (isoDate === localDateKey(now))
    return copy.timeline.today + " · " + formatted
  if (isoDate === localDateKey(yesterday))
    return copy.timeline.yesterday + " · " + formatted
  return formatted
}
