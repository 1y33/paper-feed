export type Paper = {
  id: string
  title: string
  summary: string
  authors: string[]
  published: string
  categories: string[]
  fetched_at?: number
  keywords?: string[]
  score: number
  vote?: number
  rank?: number
  why?: string[]
  saved?: boolean
  read?: boolean
  note?: string
  seen?: boolean
  saved_at?: number
}
export type Keyword = {
  id: number
  query: string
  count: number
  total: number
}
export type Status = {
  running: boolean
  last_run: number | null
  last_new: number
  error: string | null
  min_score: number
  saved: number
  unread: number
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...init,
  })
  if (!r.ok)
    throw new Error((await r.json().catch(() => null))?.detail ?? r.statusText)
  return r.json()
}

export const api = {
  keywords: () => req<Keyword[]>("/api/keywords"),
  addKeyword: (query: string) =>
    req<Keyword>("/api/keywords", {
      method: "POST",
      body: JSON.stringify({ query }),
    }),
  deleteKeyword: (id: number) =>
    req("/api/keywords/" + id, { method: "DELETE" }),
  papers: (keywordId: number | null, offset: number, all: boolean) =>
    req<Paper[]>(
      `/api/papers?limit=60&offset=${offset}&all=${all}` +
        (keywordId ? `&keyword_id=${keywordId}` : "")
    ),
  feed: (offset: number) => req<Paper[]>(`/api/feed?limit=60&offset=${offset}`),
  vote: (p: Paper, vote: number) =>
    req(`/api/papers/${p.id}/vote`, {
      method: "POST",
      body: JSON.stringify({ vote, paper: p }),
    }),
  save: (p: Paper, saved: boolean) =>
    req(`/api/papers/${p.id}/save`, {
      method: "POST",
      body: JSON.stringify({ saved, paper: p }),
    }),
  seen: (p: Paper) => req(`/api/papers/${p.id}/seen`, { method: "POST" }),
  saved: (read: boolean | null) =>
    req<Paper[]>("/api/saved" + (read === null ? "" : `?read=${read}`)),
  updateSaved: (p: Paper, patch: { read?: boolean; note?: string }) =>
    req(`/api/saved/${p.id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  search: (q: string) => req<Paper[]>("/api/search?q=" + encodeURIComponent(q)),
  related: (p: Paper) =>
    req<Paper[]>(
      `/api/papers/${p.id}/related?title=${encodeURIComponent(p.title)}`
    ),
  refresh: () => req("/api/refresh", { method: "POST" }),
  status: () => req<Status>("/api/status"),
}
