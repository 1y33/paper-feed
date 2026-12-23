import { BookmarkIcon, ClockIcon, SparklesIcon } from "lucide-react"
import type { LucideIcon } from "lucide-react"

import { copy } from "@/lib/copy"

// "foryou" = ranked feed, "latest" = all papers newest first, "saved" = reading list, number = one keyword
export type View = "foryou" | "latest" | "saved" | number
export type SavedFilter = "unread" | "read" | "all"
export type ViewItem = {
  id: View
  label: string
  icon: LucideIcon
  count?: number
}

export function buildViews(unread: number): ViewItem[] {
  return [
    { id: "foryou", label: copy.views.foryou, icon: SparklesIcon },
    { id: "latest", label: copy.views.latest, icon: ClockIcon },
    {
      id: "saved",
      label: copy.views.saved,
      icon: BookmarkIcon,
      count: unread || undefined,
    },
  ]
}

export function isViewSelected(
  active: View,
  candidate: View,
  searchOpen: boolean
): boolean {
  return active === candidate && !searchOpen
}
