import { useState } from "react"
import { PlusIcon, XIcon } from "lucide-react"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupInput,
} from "@/components/ui/input-group"
import { Separator } from "@/components/ui/separator"
import type { Keyword } from "@/lib/api"
import { copy } from "@/lib/copy"
import { formatAgo } from "@/lib/format"
import { isViewSelected, type View, type ViewItem } from "@/lib/views"

type Props = {
  views: ViewItem[]
  active: View
  searchOpen: boolean
  onNavigate: (view: View) => void
  keywords: Keyword[]
  onAddKeyword: (query: string) => Promise<boolean>
  onRemoveKeyword: (keyword: Keyword) => void
  savedCount: number
  lastRun: number | null
}

export function AppSidebar({
  views,
  active,
  searchOpen,
  onNavigate,
  keywords,
  onAddKeyword,
  onRemoveKeyword,
  savedCount,
  lastRun,
}: Props) {
  const [draft, setDraft] = useState("")
  return (
    <aside className="sticky top-[61px] hidden h-[calc(100svh-61px)] w-64 shrink-0 flex-col gap-3 overflow-y-auto border-r p-4 md:flex">
      <nav className="flex flex-col gap-1" aria-label={copy.nav.viewsLabel}>
        {views.map((view) => (
          <Button
            key={view.id}
            variant={
              isViewSelected(active, view.id, searchOpen)
                ? "secondary"
                : "ghost"
            }
            className="justify-start"
            onClick={() => onNavigate(view.id)}
          >
            <view.icon data-icon="inline-start" />
            {view.label}
            {view.count && (
              <Badge
                variant="outline"
                className="ml-auto"
                title={copy.keywords.savedBadgeTitle(view.count, savedCount)}
              >
                {view.count}
              </Badge>
            )}
          </Button>
        ))}
      </nav>
      <Separator />
      <h2 className="px-2 text-xs font-medium text-muted-foreground">
        {copy.keywords.heading}
      </h2>
      <form
        onSubmit={async (event) => {
          event.preventDefault()
          if (await onAddKeyword(draft)) setDraft("")
        }}
      >
        <InputGroup>
          <InputGroupInput
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            placeholder={copy.keywords.newPlaceholder}
          />
          <InputGroupAddon align="inline-end">
            <InputGroupButton
              type="submit"
              size="icon-xs"
              aria-label={copy.keywords.addAria}
            >
              <PlusIcon />
            </InputGroupButton>
          </InputGroupAddon>
        </InputGroup>
      </form>
      <nav className="flex flex-col gap-1" aria-label={copy.nav.keywordsLabel}>
        {keywords.map((keyword) => (
          <div key={keyword.id} className="group flex items-center">
            <Button
              variant={
                isViewSelected(active, keyword.id, searchOpen)
                  ? "secondary"
                  : "ghost"
              }
              className="min-w-0 flex-1 justify-between"
              onClick={() => onNavigate(keyword.id)}
            >
              <span className="truncate">{keyword.query}</span>
              <Badge variant="outline">{keyword.count}</Badge>
            </Button>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={copy.keywords.deleteAria(keyword.query)}
              className="opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
              onClick={() => onRemoveKeyword(keyword)}
            >
              <XIcon />
            </Button>
          </div>
        ))}
      </nav>
      <p className="mt-auto text-xs text-muted-foreground">
        {copy.refresh.lastFetch(formatAgo(lastRun))}
      </p>
    </aside>
  )
}
