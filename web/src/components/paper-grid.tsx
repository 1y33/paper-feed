import { memo, useEffect, useRef } from "react"

import { PaperCard, type CardActions } from "@/components/paper-card"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from "@/components/ui/empty"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import type { Paper } from "@/lib/api"
import { GRID_CLASS, SKELETON_CARDS } from "@/lib/constants"
import { copy } from "@/lib/copy"
import { groupByPublicationDay } from "@/lib/timeline"
import { isNewPaper } from "@/lib/visit"

type Props = {
  papers: Paper[]
  loading: boolean
  actions: CardActions
  previousVisit: number
  empty?: keyof typeof copy.empty
  groupByDay?: boolean
}

export const PaperGrid = memo(function PaperGrid({
  papers,
  loading,
  actions,
  previousVisit,
  empty = "feed",
  groupByDay = false,
}: Props) {
  if (loading && !papers.length)
    return (
      <div className={GRID_CLASS}>
        {Array.from({ length: SKELETON_CARDS }, (_, index) => (
          <Skeleton key={index} className="h-[30rem]" />
        ))}
      </div>
    )
  if (!papers.length)
    return (
      <Empty>
        <EmptyHeader>
          <EmptyTitle>{copy.empty[empty].title}</EmptyTitle>
          <EmptyDescription>{copy.empty[empty].text}</EmptyDescription>
        </EmptyHeader>
      </Empty>
    )

  const renderCard = (paper: Paper) => (
    <PaperCard
      key={paper.id}
      paper={paper}
      isNew={isNewPaper(paper, previousVisit)}
      {...actions}
    />
  )

  if (!groupByDay)
    return <div className={GRID_CLASS}>{papers.map(renderCard)}</div>

  const groups = groupByPublicationDay(papers)
  return (
    <div className="flex flex-col gap-8">
      {groups.map((group) => (
        <section key={group.date} className="flex flex-col gap-4">
          <div className="flex items-center gap-3">
            <span className="shrink-0 text-sm font-semibold">
              {group.label}
            </span>
            <span className="shrink-0 rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground">
              {copy.timeline.papers(group.papers.length)}
            </span>
            <span className="h-px flex-1 bg-border" aria-hidden="true" />
          </div>
          <div className={GRID_CLASS}>{group.papers.map(renderCard)}</div>
        </section>
      ))}
    </div>
  )
})

/** Calls onHit when the element scrolls into view: infinite scroll without a button. */
export function LoadMore({
  onHit,
  loading,
}: {
  onHit: () => void
  loading: boolean
}) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const element = ref.current
    if (!element || loading) return
    const observer = new IntersectionObserver(
      (entries) => entries[0].isIntersecting && onHit(),
      { rootMargin: "800px" }
    )
    observer.observe(element)
    return () => observer.disconnect()
  }, [onHit, loading])
  return (
    <div ref={ref} className="flex justify-center py-4">
      {loading && <Spinner />}
    </div>
  )
}
