import type { RefObject } from "react"
import {
  CalendarDaysIcon,
  EyeIcon,
  EyeOffIcon,
  MoonIcon,
  RefreshCwIcon,
  SearchIcon,
  SunIcon,
} from "lucide-react"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupInput,
} from "@/components/ui/input-group"
import { Spinner } from "@/components/ui/spinner"
import type { Keyword } from "@/lib/api"
import { ASSET_VERSION } from "@/lib/constants"
import { copy } from "@/lib/copy"
import { formatAgo } from "@/lib/format"
import { isViewSelected, type View, type ViewItem } from "@/lib/views"

type Props = {
  query: string
  onQueryChange: (value: string) => void
  onSearch: () => void
  searchRef: RefObject<HTMLInputElement | null>
  showOff: boolean
  minScore: number
  onToggleShowOff: () => void
  groupByDay: boolean
  onToggleGroupByDay: () => void
  running: boolean
  lastRun: number | null
  onRefresh: () => void
  dark: boolean
  onToggleTheme: () => void
  views: ViewItem[]
  keywords: Keyword[]
  active: View
  searchOpen: boolean
  onNavigate: (view: View) => void
}

export function AppHeader({
  query,
  onQueryChange,
  onSearch,
  searchRef,
  showOff,
  minScore,
  onToggleShowOff,
  groupByDay,
  onToggleGroupByDay,
  running,
  lastRun,
  onRefresh,
  dark,
  onToggleTheme,
  views,
  keywords,
  active,
  searchOpen,
  onNavigate,
}: Props) {
  return (
    <header className="sticky top-0 z-10 border-b bg-background/95 backdrop-blur">
      <div className="flex items-center gap-3 px-4 py-3">
        <img
          src={"/logo.svg?v=" + ASSET_VERSION}
          alt=""
          className="size-8 rounded-[10px] shadow-sm"
        />
        <h1 className="hidden font-semibold lg:block">{copy.brand}</h1>
        <form
          className="mx-auto w-full max-w-xl"
          onSubmit={(event) => {
            event.preventDefault()
            onSearch()
          }}
        >
          <InputGroup>
            <InputGroupAddon>
              <SearchIcon />
            </InputGroupAddon>
            <InputGroupInput
              ref={searchRef}
              value={query}
              onChange={(event) => onQueryChange(event.target.value)}
              placeholder={copy.search.placeholder}
              aria-keyshortcuts="/"
            />
            <InputGroupAddon align="inline-end">
              <kbd className="hidden rounded border px-1.5 text-xs text-muted-foreground sm:inline">
                /
              </kbd>
              <InputGroupButton type="submit">
                {copy.search.submit}
              </InputGroupButton>
            </InputGroupAddon>
          </InputGroup>
        </form>
        <Button
          variant={groupByDay ? "secondary" : "outline"}
          onClick={onToggleGroupByDay}
          title={copy.timeline.toggleTitle}
          aria-pressed={groupByDay}
        >
          <CalendarDaysIcon data-icon="inline-start" />
          <span className="hidden lg:inline">{copy.timeline.toggle}</span>
        </Button>
        <Button
          variant={showOff ? "secondary" : "outline"}
          onClick={onToggleShowOff}
          title={copy.filters.title(minScore)}
          aria-pressed={showOff}
        >
          {showOff ? (
            <EyeIcon data-icon="inline-start" />
          ) : (
            <EyeOffIcon data-icon="inline-start" />
          )}
          <span className="hidden sm:inline">
            {showOff ? copy.filters.showing : copy.filters.hidden}
          </span>
        </Button>
        <Button
          variant="outline"
          onClick={onRefresh}
          disabled={running}
          title={copy.refresh.lastFetchTitle(formatAgo(lastRun))}
        >
          {running ? (
            <Spinner data-icon="inline-start" />
          ) : (
            <RefreshCwIcon data-icon="inline-start" />
          )}
          <span className="hidden sm:inline">
            {running ? copy.refresh.fetching : copy.refresh.refresh}
          </span>
        </Button>
        <Button
          variant="ghost"
          size="icon"
          aria-label={dark ? copy.theme.toLight : copy.theme.toDark}
          title={copy.theme.toggleTitle}
          onClick={onToggleTheme}
        >
          {dark ? <SunIcon /> : <MoonIcon />}
        </Button>
      </div>
      {/* phones: the sidebar is hidden, so views and keywords scroll sideways here */}
      <nav
        className="flex gap-1 overflow-x-auto px-4 pb-2 md:hidden"
        aria-label={copy.nav.viewsLabel}
      >
        {views.map((view) => (
          <Button
            key={view.id}
            size="sm"
            variant={
              isViewSelected(active, view.id, searchOpen)
                ? "secondary"
                : "ghost"
            }
            onClick={() => onNavigate(view.id)}
          >
            <view.icon data-icon="inline-start" />
            {view.label}
            {view.count && <Badge variant="outline">{view.count}</Badge>}
          </Button>
        ))}
        {keywords.map((keyword) => (
          <Button
            key={keyword.id}
            size="sm"
            variant={
              isViewSelected(active, keyword.id, searchOpen)
                ? "secondary"
                : "ghost"
            }
            onClick={() => onNavigate(keyword.id)}
          >
            {keyword.query}
          </Button>
        ))}
      </nav>
    </header>
  )
}
