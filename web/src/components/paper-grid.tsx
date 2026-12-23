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
import { isNewPaper } from "@/lib/visit"

type Props = {
  papers: Paper[]
  loading: boolean
  actions: CardActions
  previousVisit: number
  empty?: keyof typeof copy.empty
}

export const PaperGrid = memo(function PaperGrid({
  papers,
  loading,
  actions,
  previousVisit,
  empty = "feed",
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
  return (
    <div className={GRID_CLASS}>
      {papers.map((paper) => (
        <PaperCard
          key={paper.id}
          paper={paper}
          isNew={isNewPaper(paper, previousVisit)}
          {...actions}
        />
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
