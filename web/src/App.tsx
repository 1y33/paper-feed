import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react"
import { ArrowLeftIcon, BookmarkPlusIcon, DownloadIcon } from "lucide-react"
import { toast } from "sonner"

import { AppHeader } from "@/components/app-header"
import { AppSidebar } from "@/components/app-sidebar"
import { type CardActions } from "@/components/paper-card"
import { LoadMore, PaperGrid } from "@/components/paper-grid"
import { useTheme } from "@/components/theme-provider"
import { Toaster } from "@/components/ui/sonner"
import { Button } from "@/components/ui/button"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useServerStatus } from "@/hooks/use-server-status"
import { api, type Keyword, type Paper } from "@/lib/api"
import { PAGE_SIZE, TIMELINE_KEY } from "@/lib/constants"
import { copy } from "@/lib/copy"
import { buildViews, type SavedFilter, type View } from "@/lib/views"
import { readPreviousVisit } from "@/lib/visit"

// The related sheet is only opened on demand, so it is split into its own chunk.
const RelatedSheet = lazy(() =>
  import("@/components/related-sheet").then((module) => ({
    default: module.RelatedSheet,
  }))
)

// Papers fetched since the previous visit are marked "new".
const PREVIOUS_VISIT = readPreviousVisit()

type Patch = Partial<Pick<Paper, "vote" | "saved" | "read" | "note" | "seen">>
type SearchState = { q: string; results: Paper[]; loading: boolean }
type RelatedState = { stack: Paper[]; results: Paper[]; loading: boolean }

export function App() {
  const { theme, setTheme } = useTheme()
  const dark =
    theme === "dark" ||
    (theme === "system" &&
      window.matchMedia("(prefers-color-scheme: dark)").matches)

  const [active, setActive] = useState<View>("foryou")
  const [savedFilter, setSavedFilter] = useState<SavedFilter>("unread")
  const [showOff, setShowOff] = useState(false)
  const [groupByDay, setGroupByDay] = useState(() => {
    try {
      return localStorage.getItem(TIMELINE_KEY) === "1"
    } catch {
      return false
    }
  })
  // local edits (votes, saves, notes) layered over whatever list is showing; they mirror the server
  const [patch, setPatch] = useState<Record<string, Patch>>({})
  const [papers, setPapers] = useState<Paper[]>([])
  const [loading, setLoading] = useState(true)
  const [more, setMore] = useState(true)
  const [query, setQuery] = useState("")
  const searchRef = useRef<HTMLInputElement>(null)
  const [search, setSearch] = useState<SearchState | null>(null)
  const [related, setRelated] = useState<RelatedState | null>(null)

  // first page per view: switching tabs paints instantly, then refreshes in the background
  const pageCache = useRef<Record<string, Paper[]>>({})
  const requestId = useRef(0)
  // latest values for the memoized card actions, so their identity never changes per render
  const actionState = useRef({
    active,
    savedFilter,
    searchOpen: search !== null,
  })
  const papersRef = useRef<Paper[]>([])

  useEffect(() => {
    actionState.current = { active, savedFilter, searchOpen: search !== null }
  }, [active, savedFilter, search])
  useEffect(() => {
    try {
      localStorage.setItem(TIMELINE_KEY, groupByDay ? "1" : "0")
    } catch {
      // storage unavailable: keep the in-memory preference only
    }
  }, [groupByDay])
  useEffect(() => {
    papersRef.current = papers
  }, [papers])

  const loadFeed = useCallback(
    async (
      view: View,
      offset = 0,
      all = false,
      filter: SavedFilter = "unread"
    ) => {
      const key = `${view}|${filter}|${all}`
      const id = ++requestId.current
      if (offset === 0) {
        const cached = pageCache.current[key]
        if (cached) {
          setPapers(cached)
          setLoading(false)
        } else {
          setPapers([])
          setLoading(true)
        }
      } else {
        setLoading(true)
      }
      try {
        const page =
          view === "foryou"
            ? await api.feed(offset)
            : view === "saved"
              ? await api.saved(filter === "all" ? null : filter === "read")
              : await api.papers(view === "latest" ? null : view, offset, all)
        if (id !== requestId.current) return // a newer view/filter request won the race
        if (offset === 0) pageCache.current[key] = page
        setPapers((previous) => (offset ? [...previous, ...page] : page))
        setMore(view !== "saved" && page.length === PAGE_SIZE)
      } catch (error) {
        if (id === requestId.current) toast.error(String(error))
      } finally {
        if (id === requestId.current) setLoading(false)
      }
    },
    []
  )

  useEffect(() => {
    void loadFeed(active, 0, showOff, savedFilter)
  }, [active, showOff, savedFilter, loadFeed])

  const resetAndReload = useCallback(() => {
    pageCache.current = {}
    if (active !== "saved") loadFeed(active, 0, showOff, savedFilter)
  }, [active, showOff, savedFilter, loadFeed])

  const {
    status,
    minScore,
    keywords,
    refreshKeywords,
    adjustCounts,
    markRunning,
  } = useServerStatus(resetAndReload)

  // "/" focuses search
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (
        event.key !== "/" ||
        (event.target as HTMLElement).closest(
          "input, textarea, [contenteditable='true']"
        )
      )
        return
      event.preventDefault()
      searchRef.current?.focus()
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [])

  const onTopic = useCallback(
    (items: Paper[]) =>
      showOff
        ? items
        : items.filter((paper) => paper.score >= minScore || paper.saved),
    [showOff, minScore]
  )
  const withPatch = useCallback(
    (paper: Paper): Paper => {
      const changes = patch[paper.id]
      return changes ? { ...paper, ...changes } : paper
    },
    [patch]
  )
  const applyPatch = useCallback((id: string, changes: Patch) => {
    setPatch((previous) => ({
      ...previous,
      [id]: { ...previous[id], ...changes },
    }))
  }, [])

  const go = useCallback((view: View) => {
    setSearch(null)
    setActive(view)
    window.scrollTo({ top: 0 })
  }, [])

  const refresh = async () => {
    await api.refresh()
    markRunning()
  }

  const addKeyword = async (raw: string): Promise<boolean> => {
    const planned = raw.trim()
    if (!planned) return false
    try {
      await api.addKeyword(planned)
      markRunning()
      refreshKeywords()
      toast.success(copy.toasts.keywordAdded(planned))
      return true
    } catch (error) {
      toast.error(String(error))
      return false
    }
  }

  const removeKeyword = async (keyword: Keyword) => {
    await api.deleteKeyword(keyword.id)
    pageCache.current = {}
    if (active === keyword.id) setActive("foryou")
    else void loadFeed(active, 0, showOff, savedFilter)
    refreshKeywords()
  }

  const runSearch = async (planned: string) => {
    if (!planned.trim()) return
    setSearch({ q: planned, results: [], loading: true })
    try {
      setSearch({
        q: planned,
        results: await api.search(planned),
        loading: false,
      })
    } catch (error) {
      toast.error(String(error))
      setSearch({ q: planned, results: [], loading: false })
    }
  }

  const openRelated = useCallback(async (paper: Paper, stack: Paper[] = []) => {
    setRelated({ stack: [...stack, paper], results: [], loading: true })
    try {
      const results = await api.related(paper)
      setRelated((current) =>
        current && current.stack.at(-1)?.id === paper.id
          ? { ...current, results, loading: false }
          : current
      )
    } catch (error) {
      toast.error(String(error))
      setRelated((current) => current && { ...current, loading: false })
    }
  }, [])

  /** Take a paper out of the current list, with an Undo that puts it back where it was. */
  const removeFromList = useCallback(
    (paper: Paper, message: string, undo: () => Promise<unknown>) => {
      const index = papersRef.current.findIndex((item) => item.id === paper.id)
      if (index < 0) return void toast.success(message)
      setPapers((previous) => previous.filter((item) => item.id !== paper.id))
      for (const key in pageCache.current)
        pageCache.current[key] = pageCache.current[key].filter(
          (item) => item.id !== paper.id
        )
      toast.success(message, {
        action: {
          label: copy.toasts.undo,
          onClick: async () => {
            await undo()
            setPapers((previous) => [
              ...previous.slice(0, index),
              paper,
              ...previous.slice(index),
            ])
          },
        },
      })
    },
    []
  )

  const actions = useMemo<CardActions>(
    () => ({
      onVote: async (paper, vote) => {
        try {
          await api.vote(paper, vote)
          applyPatch(paper.id, { vote })
          const { active: view, searchOpen } = actionState.current
          if (vote === -1 && view !== "saved" && !searchOpen)
            removeFromList(paper, copy.toasts.hidden, async () => {
              await api.vote(paper, 0)
              applyPatch(paper.id, { vote: 0 })
            })
          else if (vote !== 0)
            toast.success(vote === 1 ? copy.toasts.liked : copy.toasts.disliked)
        } catch (error) {
          toast.error(String(error))
        }
      },
      onSave: async (paper, saved) => {
        try {
          await api.save(paper, saved)
          applyPatch(paper.id, {
            saved,
            read: false,
            note: saved ? paper.note : "",
          })
          adjustCounts(saved ? 1 : -1, saved ? 1 : paper.read ? 0 : -1)
          const { active: view } = actionState.current
          if (!saved && view === "saved")
            removeFromList(paper, copy.toasts.removedFromSaved, async () => {
              await api.save(paper, true)
              if (paper.note || paper.read)
                await api.updateSaved(paper, {
                  note: paper.note,
                  read: paper.read,
                })
              applyPatch(paper.id, {
                saved: true,
                read: paper.read,
                note: paper.note,
              })
            })
          else if (saved)
            toast.success(copy.toasts.savedForLater, {
              action: {
                label: copy.toasts.viewSaved,
                onClick: () => go("saved"),
              },
            })
        } catch (error) {
          toast.error(String(error))
        }
      },
      onUpdate: async (paper, update) => {
        try {
          await api.updateSaved(paper, update)
          applyPatch(paper.id, update)
          if (update.read !== undefined) {
            adjustCounts(0, update.read ? -1 : 1)
            const { active: view, savedFilter: filter } = actionState.current
            const filteredOut =
              view === "saved" &&
              filter !== "all" &&
              update.read !== (filter === "read")
            if (filteredOut)
              removeFromList(
                paper,
                update.read
                  ? copy.toasts.markedRead
                  : copy.toasts.movedToUnread,
                () => api.updateSaved(paper, { read: !update.read })
              )
          } else toast.success(copy.toasts.noteSaved)
        } catch (error) {
          toast.error(String(error))
        }
      },
      onOpen: (paper) => {
        if (paper.seen) return
        applyPatch(paper.id, { seen: true })
        api.seen(paper).catch(() => {})
      },
      onRelated: (paper) => openRelated(paper),
    }),
    [adjustCounts, applyPatch, go, openRelated, removeFromList]
  )

  const loadMore = useCallback(
    () => loadFeed(active, papers.length, showOff, savedFilter),
    [loadFeed, active, papers.length, showOff, savedFilter]
  )

  // withPatch keeps the same object when a paper has no local edit, so memoized cards skip re-renders
  const visiblePapers = useMemo(
    () => papers.map(withPatch),
    [papers, withPatch]
  )
  const searchPapers = useMemo(
    () => (search ? onTopic(search.results.map(withPatch)) : []),
    [search, onTopic, withPatch]
  )

  const views = buildViews(status.unread)
  const searchOpen = search !== null

  return (
    <div className="flex min-h-svh flex-col">
      <AppHeader
        query={query}
        onQueryChange={setQuery}
        onSearch={() => runSearch(query)}
        searchRef={searchRef}
        showOff={showOff}
        minScore={minScore}
        onToggleShowOff={() => setShowOff((value) => !value)}
        groupByDay={groupByDay}
        onToggleGroupByDay={() => setGroupByDay((value) => !value)}
        running={status.running}
        lastRun={status.lastRun}
        onRefresh={refresh}
        dark={dark}
        onToggleTheme={() => setTheme(dark ? "light" : "dark")}
        views={views}
        keywords={keywords}
        active={active}
        searchOpen={searchOpen}
        onNavigate={go}
      />

      <div className="flex flex-1">
        <AppSidebar
          views={views}
          active={active}
          searchOpen={searchOpen}
          onNavigate={go}
          keywords={keywords}
          onAddKeyword={addKeyword}
          onRemoveKeyword={removeKeyword}
          savedCount={status.saved}
          lastRun={status.lastRun}
        />

        <main className="flex min-w-0 flex-1 flex-col gap-4 p-4">
          {search ? (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setSearch(null)}
                >
                  <ArrowLeftIcon data-icon="inline-start" />
                  {copy.search.back}
                </Button>
                <h2 className="font-medium">
                  {copy.search.resultsFor(search.q)}
                </h2>
                <Button
                  size="sm"
                  variant="outline"
                  className="ml-auto"
                  onClick={() => addKeyword(search.q)}
                >
                  <BookmarkPlusIcon data-icon="inline-start" />
                  {copy.search.saveAsKeyword}
                </Button>
              </div>
              <PaperGrid
                papers={searchPapers}
                loading={search.loading}
                actions={actions}
                previousVisit={PREVIOUS_VISIT}
                groupByDay={groupByDay}
              />
            </>
          ) : (
            <>
              {active === "foryou" && (
                <p className="text-sm text-muted-foreground">
                  {copy.feed.description}
                </p>
              )}
              {active === "saved" && (
                <div className="flex flex-wrap items-center gap-2">
                  <Tabs
                    value={savedFilter}
                    onValueChange={(value) =>
                      setSavedFilter(value as SavedFilter)
                    }
                  >
                    <TabsList>
                      <TabsTrigger value="unread">
                        {copy.saved.tabs.unread}
                      </TabsTrigger>
                      <TabsTrigger value="read">
                        {copy.saved.tabs.read}
                      </TabsTrigger>
                      <TabsTrigger value="all">
                        {copy.saved.tabs.all(status.saved)}
                      </TabsTrigger>
                    </TabsList>
                  </Tabs>
                  <Button
                    size="sm"
                    variant="outline"
                    className="ml-auto"
                    disabled={!status.saved}
                    nativeButton={false}
                    render={<a href="/api/saved/export.bib" download />}
                  >
                    <DownloadIcon data-icon="inline-start" />
                    {copy.saved.export}
                  </Button>
                </div>
              )}
              <PaperGrid
                papers={visiblePapers}
                loading={loading}
                actions={actions}
                previousVisit={PREVIOUS_VISIT}
                empty={active === "saved" ? "saved" : "feed"}
                groupByDay={groupByDay}
              />
              {more && papers.length > 0 && (
                <LoadMore onHit={loadMore} loading={loading} />
              )}
            </>
          )}
        </main>
      </div>

      {related && (
        <Suspense fallback={null}>
          <RelatedSheet
            open
            stack={related.stack}
            papers={onTopic(related.results.map(withPatch))}
            loading={related.loading}
            actions={actions}
            onClose={() => setRelated(null)}
            onBack={() => {
              if (related.stack.length < 2) return
              void openRelated(
                related.stack.at(-2)!,
                related.stack.slice(0, -2)
              )
            }}
            onSelectRelated={(paper) => {
              void openRelated(paper, related.stack)
            }}
          />
        </Suspense>
      )}
      <Toaster />
    </div>
  )
}

export default App
