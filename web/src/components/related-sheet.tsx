import { ArrowLeftIcon } from "lucide-react"

import { PaperCard, type CardActions } from "@/components/paper-card"
import { Button } from "@/components/ui/button"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Skeleton } from "@/components/ui/skeleton"
import type { Paper } from "@/lib/api"
import { RELATED_SKELETON_CARDS } from "@/lib/constants"
import { copy } from "@/lib/copy"

type Props = {
  open: boolean
  stack: Paper[]
  papers: Paper[]
  loading: boolean
  actions: CardActions
  onClose: () => void
  onBack: () => void
  onSelectRelated: (paper: Paper) => void
}

export function RelatedSheet({
  open,
  stack,
  papers,
  loading,
  actions,
  onClose,
  onBack,
  onSelectRelated,
}: Props) {
  const top = stack.at(-1)
  return (
    <Sheet open={open} onOpenChange={(isOpen) => !isOpen && onClose()}>
      <SheetContent className="w-full overflow-y-auto data-[side=right]:w-full data-[side=right]:sm:max-w-3xl">
        <SheetHeader>
          <SheetTitle>{copy.related.title}</SheetTitle>
          <SheetDescription className="line-clamp-2">
            {top?.title}
          </SheetDescription>
          {stack.length > 1 && (
            <Button
              variant="ghost"
              size="sm"
              className="self-start"
              onClick={onBack}
            >
              <ArrowLeftIcon data-icon="inline-start" />
              {copy.related.back}
            </Button>
          )}
        </SheetHeader>
        <div className="px-4 pb-4">
          <div className="grid gap-4 sm:grid-cols-2">
            {loading
              ? Array.from({ length: RELATED_SKELETON_CARDS }, (_, index) => (
                  <Skeleton key={index} className="h-[30rem]" />
                ))
              : papers.map((paper) => (
                  <PaperCard
                    key={paper.id}
                    paper={paper}
                    {...actions}
                    onRelated={onSelectRelated}
                  />
                ))}
          </div>
        </div>
      </SheetContent>
    </Sheet>
  )
}
