import { memo, useEffect, useRef, useState } from "react"
import {
  BookmarkCheckIcon,
  BookmarkIcon,
  CheckIcon,
  ExternalLinkIcon,
  FileTextIcon,
  NetworkIcon,
  ThumbsDownIcon,
  ThumbsUpIcon,
} from "lucide-react"

import type { Paper } from "@/lib/api"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Textarea } from "@/components/ui/textarea"
import { THUMB_RETRIES, THUMB_RETRY_BASE_MS } from "@/lib/constants"
import { copy } from "@/lib/copy"

export type CardActions = {
  onVote: (p: Paper, v: number) => void
  onSave: (p: Paper, saved: boolean) => void
  onRelated: (p: Paper) => void
  onOpen: (p: Paper) => void
  onUpdate: (p: Paper, patch: { read?: boolean; note?: string }) => void
}

type Props = CardActions & { paper: Paper; isNew?: boolean }

/** First-page preview. Missing thumbnails are rendered in the background by the backend, which
 *  answers 404 until the file exists: retry with backoff instead of showing a broken image. */
function Thumb({ paper, alt = "" }: { paper: Paper; alt?: string }) {
  const [attempt, setAttempt] = useState(0)
  const [loaded, setLoaded] = useState(false)
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(timer.current), [])
  const failed = attempt > THUMB_RETRIES
  return (
    <>
      {!loaded && failed && (
        <div
          className="absolute inset-0 flex items-center justify-center bg-muted text-xs text-muted-foreground"
          aria-hidden="true"
        >
          {copy.card.noPreview}
        </div>
      )}
      {!loaded && !failed && (
        <div
          className="absolute inset-0 animate-pulse bg-muted"
          aria-hidden="true"
        />
      )}
      {!failed && (
        <img
          key={attempt}
          src={`/api/papers/${paper.id}/thumb?retry=${attempt}`}
          alt={alt}
          loading="lazy"
          decoding="async"
          width={680}
          height={880}
          onLoad={() => setLoaded(true)}
          onError={() => {
            if (attempt >= THUMB_RETRIES) return
            timer.current = window.setTimeout(
              () => setAttempt((current) => current + 1),
              THUMB_RETRY_BASE_MS + attempt * THUMB_RETRY_BASE_MS
            )
          }}
          className={
            "h-full w-full object-cover object-top transition-opacity duration-300 " +
            (loaded ? "opacity-100" : "opacity-0")
          }
        />
      )}
    </>
  )
}

function Badges({ paper, isNew }: Pick<Props, "paper" | "isNew">) {
  return (
    <div className="flex flex-wrap gap-1">
      {isNew && <Badge>{copy.card.newBadge}</Badge>}
      {paper.saved && paper.read && (
        <Badge variant="secondary">{copy.card.readBadge}</Badge>
      )}
      <Badge variant="outline" title={copy.card.scoreTitle}>
        ★ {paper.score}
      </Badge>
      {paper.keywords?.map((keyword) => (
        <Badge key={keyword} variant="secondary">
          {keyword}
        </Badge>
      ))}
      {paper.categories.slice(0, 3).map((category) => (
        <Badge key={category} variant="outline">
          {category}
        </Badge>
      ))}
    </div>
  )
}

function Why({ why }: { why?: string[] }) {
  if (!why?.length) return null
  return (
    <ul
      className="flex flex-wrap gap-x-2 gap-y-0.5 text-xs text-muted-foreground"
      aria-label={copy.card.whyLabel}
    >
      {why.map((reason, index) => (
        <li key={reason} className="max-w-full truncate">
          {index > 0 && <span aria-hidden="true">· </span>}
          {reason}
        </li>
      ))}
    </ul>
  )
}

function SaveButton({
  paper,
  onSave,
  labeled,
}: Pick<Props, "paper" | "onSave"> & { labeled?: boolean }) {
  const Icon = paper.saved ? BookmarkCheckIcon : BookmarkIcon
  return (
    <Button
      variant={paper.saved ? "default" : "outline"}
      size={labeled ? "sm" : "icon-sm"}
      aria-label={
        paper.saved ? copy.card.removeFromSaved : copy.card.saveForLater
      }
      aria-pressed={!!paper.saved}
      title={paper.saved ? copy.card.savedTitle : copy.card.saveTitle}
      onClick={() => onSave(paper, !paper.saved)}
    >
      <Icon data-icon={labeled ? "inline-start" : undefined} />
      {labeled && (paper.saved ? copy.card.saved : copy.card.save)}
    </Button>
  )
}

function Actions(props: Props & { inDialog?: boolean }) {
  const { paper, onVote, onRelated, inDialog } = props
  const vote = paper.vote ?? 0
  const link = (href: string) => (
    <a href={href} target="_blank" rel="noreferrer" />
  )
  return (
    <>
      <SaveButton {...props} labeled={inDialog} />
      <Button
        variant={inDialog ? "outline" : "ghost"}
        size={inDialog ? "sm" : "icon-sm"}
        nativeButton={false}
        aria-label={copy.card.openArxiv}
        title={copy.card.openArxiv}
        render={link(`https://arxiv.org/abs/${paper.id}`)}
      >
        <ExternalLinkIcon data-icon={inDialog ? "inline-start" : undefined} />
        {inDialog && copy.card.arxiv}
      </Button>
      <Button
        variant={inDialog ? "outline" : "ghost"}
        size={inDialog ? "sm" : "icon-sm"}
        nativeButton={false}
        aria-label={copy.card.openPdf}
        title={copy.card.openPdf}
        render={link(`https://arxiv.org/pdf/${paper.id}`)}
      >
        <FileTextIcon data-icon={inDialog ? "inline-start" : undefined} />
        {inDialog && copy.card.pdf}
      </Button>
      <Button
        variant={vote === 1 ? "default" : "ghost"}
        size="icon-sm"
        aria-label={copy.card.moreLikeThis}
        title={copy.card.moreLikeThis}
        aria-pressed={vote === 1}
        className="ml-auto"
        onClick={() => onVote(paper, vote === 1 ? 0 : 1)}
      >
        <ThumbsUpIcon />
      </Button>
      <Button
        variant={vote === -1 ? "destructive" : "ghost"}
        size="icon-sm"
        aria-label={copy.card.lessLikeThis}
        title={copy.card.lessLikeThisTitle}
        aria-pressed={vote === -1}
        onClick={() => onVote(paper, vote === -1 ? 0 : -1)}
      >
        <ThumbsDownIcon />
      </Button>
      <Button variant="outline" size="sm" onClick={() => onRelated(paper)}>
        <NetworkIcon data-icon="inline-start" />
        {copy.card.related}
      </Button>
    </>
  )
}

function NoteEditor({ paper, onUpdate }: Pick<Props, "paper" | "onUpdate">) {
  const [note, setNote] = useState(paper.note ?? "")
  const dirty = note !== (paper.note ?? "")
  return (
    <div className="flex flex-col gap-2 rounded-lg border bg-muted/40 p-3">
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-medium">{copy.card.noteHeading}</h3>
        <span className="text-xs text-muted-foreground">
          {dirty ? copy.card.noteSavingHint : ""}
        </span>
        <Button
          variant={paper.read ? "secondary" : "outline"}
          size="sm"
          className="ml-auto"
          aria-pressed={!!paper.read}
          onClick={() => onUpdate(paper, { read: !paper.read })}
        >
          <CheckIcon data-icon="inline-start" />
          {paper.read ? copy.card.read : copy.card.markAsRead}
        </Button>
      </div>
      <Textarea
        value={note}
        maxLength={5000}
        placeholder={copy.card.notePlaceholder}
        onChange={(event) => setNote(event.target.value)}
        onBlur={() => dirty && onUpdate(paper, { note })}
      />
    </div>
  )
}

export const PaperCard = memo(function PaperCard(props: Props) {
  const { paper, isNew, onOpen, onSave } = props
  const [open, setOpen] = useState(false)
  const short =
    paper.authors.slice(0, 3).join(", ") +
    (paper.authors.length > 3 ? " et al." : "")
  const show = () => {
    setOpen(true)
    onOpen(paper)
  }

  // "s" toggles save while the abstract is open (not while typing a note)
  useEffect(() => {
    if (!open) return
    const onKey = (event: KeyboardEvent) => {
      if (
        event.key !== "s" ||
        event.metaKey ||
        event.ctrlKey ||
        event.altKey ||
        event.repeat
      )
        return
      if (
        (event.target as HTMLElement).closest(
          "input, textarea, [contenteditable='true']"
        )
      )
        return
      event.preventDefault()
      onSave(paper, !paper.saved)
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [open, paper, onSave])

  return (
    <Card
      className={
        "overflow-hidden pt-0 transition-shadow hover:shadow-md" +
        (paper.saved ? " ring-2 ring-primary/30" : "")
      }
    >
      <button
        type="button"
        onClick={show}
        className="relative block h-72 cursor-pointer overflow-hidden border-b bg-white"
        aria-label={copy.card.readAbstract(paper.title)}
      >
        <Thumb paper={paper} />
      </button>
      <CardHeader>
        <CardTitle className="line-clamp-3 leading-snug">
          <button
            type="button"
            onClick={show}
            className="cursor-pointer text-left hover:underline"
          >
            {paper.title}
          </button>
        </CardTitle>
        <CardDescription>
          {paper.published.slice(0, 10)} · {short}
        </CardDescription>
        <Why why={paper.why} />
      </CardHeader>
      <CardContent className="flex flex-1 flex-col gap-3">
        <Badges paper={paper} isNew={isNew} />
        {paper.note ? (
          <p className="line-clamp-3 rounded-md border-l-2 border-primary/40 bg-muted/40 px-2 py-1 text-sm">
            {paper.note}
          </p>
        ) : (
          <p className="line-clamp-4 text-sm text-muted-foreground">
            {paper.summary}
          </p>
        )}
      </CardContent>
      <CardFooter className="gap-1">
        <Actions {...props} />
      </CardFooter>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[90svh] overflow-y-auto sm:max-w-5xl">
          <div className="grid gap-6 md:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
            <a
              href={`https://arxiv.org/pdf/${paper.id}`}
              target="_blank"
              rel="noreferrer"
              className="relative hidden aspect-[680/880] self-start overflow-hidden rounded-md border bg-white md:block"
            >
              <Thumb paper={paper} alt={copy.card.firstPageAlt(paper.title)} />
            </a>
            <div className="flex min-w-0 flex-col gap-4">
              <DialogHeader>
                <DialogTitle className="text-2xl leading-snug">
                  {paper.title}
                </DialogTitle>
                <DialogDescription>
                  {paper.published.slice(0, 10)} · arXiv:{paper.id}
                </DialogDescription>
              </DialogHeader>
              <p className="text-base text-muted-foreground">
                {paper.authors.join(", ")}
              </p>
              <Badges paper={paper} isNew={isNew} />
              <Why why={paper.why} />
              {paper.saved && (
                <NoteEditor
                  key={paper.note}
                  paper={paper}
                  onUpdate={props.onUpdate}
                />
              )}
              <div className="flex flex-col gap-2">
                <h3 className="text-base font-medium">{copy.card.abstract}</h3>
                <p className="text-lg leading-8">
                  {paper.summary || copy.card.noAbstract}
                </p>
              </div>
            </div>
          </div>
          <DialogFooter className="flex-row flex-wrap gap-2 sm:justify-start">
            <Actions
              {...props}
              inDialog
              onRelated={(p) => {
                setOpen(false)
                props.onRelated(p)
              }}
            />
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  )
})
