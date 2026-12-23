import { useCallback, useEffect, useRef, useState } from "react"
import { toast } from "sonner"

import { api, type Keyword } from "@/lib/api"
import { DEFAULT_MIN_SCORE, POLL_INTERVAL_MS } from "@/lib/constants"
import { copy } from "@/lib/copy"

export type ServerStatus = {
  running: boolean
  lastRun: number | null
  saved: number
  unread: number
}

const INITIAL: ServerStatus = {
  running: false,
  lastRun: null,
  saved: 0,
  unread: 0,
}

/**
 * Polls /api/status (paused while the tab is hidden), keeps keyword counts in sync with fetch
 * runs, and calls onFetchFinished when a fetch completes so the visible list can refresh.
 */
export function useServerStatus(onFetchFinished: () => void) {
  const [status, setStatus] = useState<ServerStatus>(INITIAL)
  const [minScore, setMinScore] = useState(DEFAULT_MIN_SCORE)
  const [keywords, setKeywords] = useState<Keyword[]>([])
  const finished = useRef(onFetchFinished)
  const lastRun = useRef<number | null | undefined>(undefined)

  useEffect(() => {
    finished.current = onFetchFinished
  }, [onFetchFinished])

  const refreshKeywords = useCallback(() => {
    api
      .keywords()
      .then(setKeywords)
      .catch((error) => toast.error(String(error)))
  }, [])

  const adjustCounts = useCallback(
    (savedDelta: number, unreadDelta: number) => {
      setStatus((current) => ({
        ...current,
        saved: current.saved + savedDelta,
        unread: current.unread + unreadDelta,
      }))
    },
    []
  )

  const markRunning = useCallback(
    () => setStatus((current) => ({ ...current, running: true })),
    []
  )

  useEffect(() => {
    let wasRunning = false
    const tick = async () => {
      if (document.hidden) return
      const next = await api.status().catch(() => null)
      if (!next) return
      setStatus((current) =>
        current.running === next.running &&
        current.lastRun === next.last_run &&
        current.saved === next.saved &&
        current.unread === next.unread
          ? current
          : {
              running: next.running,
              lastRun: next.last_run,
              saved: next.saved,
              unread: next.unread,
            }
      )
      setMinScore(next.min_score)
      const previousRun = lastRun.current
      const ranAgain =
        previousRun !== undefined && next.last_run !== previousRun
      if (previousRun === undefined || ranAgain) {
        lastRun.current = next.last_run
        refreshKeywords() // keyword counts only change after a fetch
      }
      if ((wasRunning && !next.running) || ranAgain) {
        if (wasRunning || next.last_new)
          toast.success(copy.toasts.fetched(next.last_new))
        if (next.error) toast.error(next.error)
        finished.current()
      }
      wasRunning = next.running
    }
    void tick()
    const timer = window.setInterval(tick, POLL_INTERVAL_MS)
    const onVisibility = () => {
      if (!document.hidden) void tick()
    }
    document.addEventListener("visibilitychange", onVisibility)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener("visibilitychange", onVisibility)
    }
  }, [refreshKeywords])

  return {
    status,
    minScore,
    keywords,
    refreshKeywords,
    adjustCounts,
    markRunning,
  }
}
