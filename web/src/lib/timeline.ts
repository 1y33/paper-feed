import type { Paper } from "@/lib/api"
import { formatDayLabel } from "@/lib/format"

export type DayGroup = {
  date: string
  label: string
  papers: Paper[]
}

/** Sort papers newest first and group them by UTC publication day (the date shown on cards). */
export function groupByPublicationDay(papers: Paper[]): DayGroup[] {
  const sorted = [...papers].sort((left, right) =>
    (right.published || "").localeCompare(left.published || "")
  )
  const groups: DayGroup[] = []
  const byDate = new Map<string, DayGroup>()
  for (const paper of sorted) {
    const date = (paper.published || "").slice(0, 10) || "unknown"
    let group = byDate.get(date)
    if (!group) {
      group = { date, label: formatDayLabel(date), papers: [] }
      byDate.set(date, group)
      groups.push(group)
    }
    group.papers.push(paper)
  }
  return groups
}
