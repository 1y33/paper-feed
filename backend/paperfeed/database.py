"""SQLite persistence: schema, migrations and every query the app runs."""

import json
import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from .models import (
    Candidate,
    FetchedPaper,
    Interactions,
    Keyword,
    KeywordStats,
    Paper,
    PaperSeed,
    RankInputs,
    StatusCounts,
)
from .policy import RelevancePolicy

_SCHEMA = """
CREATE TABLE IF NOT EXISTS keywords (id INTEGER PRIMARY KEY, query TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY, title TEXT, summary TEXT, authors TEXT,
    published TEXT, updated TEXT, categories TEXT, fetched_at REAL, score INTEGER);
CREATE TABLE IF NOT EXISTS paper_keywords (
    paper_id TEXT, keyword_id INTEGER, PRIMARY KEY (paper_id, keyword_id));
CREATE TABLE IF NOT EXISTS feedback (paper_id TEXT PRIMARY KEY, vote INTEGER NOT NULL, ts REAL);
CREATE TABLE IF NOT EXISTS backfill_done (keyword_id INTEGER, window TEXT, n INTEGER,
    PRIMARY KEY (keyword_id, window));
CREATE TABLE IF NOT EXISTS saved (paper_id TEXT PRIMARY KEY, ts REAL, read INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS seen (paper_id TEXT PRIMARY KEY, ts REAL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS idx_papers_published ON papers(published DESC);
CREATE INDEX IF NOT EXISTS idx_paper_keywords_kw ON paper_keywords(keyword_id, paper_id);
CREATE INDEX IF NOT EXISTS idx_saved_ts ON saved(ts);
"""

# One row per paper with its keywords and interaction state. The keyword list is a correlated
# subquery so queries can order by an index and stop at LIMIT without grouping the whole table.
_PAPER_SELECT = (
    "SELECT p.*, (SELECT GROUP_CONCAT(k.query, char(31)) FROM paper_keywords pk"
    " JOIN keywords k ON k.id = pk.keyword_id WHERE pk.paper_id = p.id) AS kw,"
    " f.vote AS vote, s.ts AS saved_ts, s.read, s.note, sn.ts AS seen_ts"
    " FROM papers p LEFT JOIN feedback f ON f.paper_id = p.id"
    " LEFT JOIN saved s ON s.paper_id = p.id LEFT JOIN seen sn ON sn.paper_id = p.id "
)

_RANK_SELECT = (
    "SELECT p.id, p.title, p.summary, p.published, p.score"
    " FROM papers p LEFT JOIN feedback f ON f.paper_id = p.id LEFT JOIN saved s ON s.paper_id = p.id "
)

_ORPHAN_PAPERS = (
    "SELECT id FROM papers WHERE id NOT IN (SELECT paper_id FROM paper_keywords)"
    " AND id NOT IN (SELECT paper_id FROM feedback) AND id NOT IN (SELECT paper_id FROM saved)"
)


def _row_to_paper(row: sqlite3.Row) -> Paper:
    return Paper(
        id=row["id"],
        title=row["title"] or "",
        summary=row["summary"] or "",
        authors=tuple(json.loads(row["authors"] or "[]")),
        published=row["published"] or "",
        categories=tuple(json.loads(row["categories"] or "[]")),
        score=row["score"] or 0,
        fetched_at=row["fetched_at"],
        keywords=tuple(row["kw"].split("\x1f")) if row["kw"] else (),
        vote=row["vote"] or 0,
        saved=row["saved_ts"] is not None,
        read=bool(row["read"]),
        note=row["note"] or "",
        seen=row["seen_ts"] is not None,
        saved_at=row["saved_ts"],
    )


class Database:
    """Owns the SQLite file; every method opens a short-lived connection and closes it."""

    def __init__(self, path: Path):
        self._path = path

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA synchronous=NORMAL")  # WAL + NORMAL: crash-safe, cheap commits
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self, *, relevance: RelevancePolicy, default_keywords: Sequence[str]) -> None:
        """Create/migrate the schema, seed keywords once, rescore only when relevance tuning changed."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(_SCHEMA)
            columns = [row[1] for row in con.execute("PRAGMA table_info(papers)")]
            if "score" not in columns:
                con.execute("ALTER TABLE papers ADD COLUMN score INTEGER")
            con.execute("CREATE INDEX IF NOT EXISTS idx_papers_score ON papers(score)")
            fingerprint = relevance.fingerprint
            stored = con.execute("SELECT value FROM meta WHERE key = 'scoring'").fetchone()
            if stored is None or stored[0] != fingerprint:
                rows = con.execute("SELECT id, title, summary, categories FROM papers").fetchall()
                con.executemany(
                    "UPDATE papers SET score = ? WHERE id = ?",
                    [
                        (relevance.score(row[1] or "", row[2] or "", json.loads(row[3] or "[]")), row[0])
                        for row in rows
                    ],
                )
                con.execute("INSERT OR REPLACE INTO meta VALUES ('scoring', ?)", (fingerprint,))
            if con.execute("SELECT 1 FROM keywords").fetchone() is None:
                con.executemany(
                    "INSERT INTO keywords (query) VALUES (?)", [(keyword,) for keyword in default_keywords]
                )

    # ---------- keywords ----------

    def keywords(self) -> list[Keyword]:
        with self._connection() as con:
            rows = con.execute("SELECT id, query FROM keywords ORDER BY query").fetchall()
        return [Keyword(id=row["id"], query=row["query"]) for row in rows]

    def keyword_stats(self, min_score: int) -> list[KeywordStats]:
        with self._connection() as con:
            rows = con.execute(
                "SELECT k.id, k.query,"
                " (SELECT COUNT(*) FROM paper_keywords pk WHERE pk.keyword_id = k.id) AS total,"
                " (SELECT COUNT(*) FROM paper_keywords pk JOIN papers p ON p.id = pk.paper_id"
                "  WHERE pk.keyword_id = k.id AND p.score >= ?) AS count"
                " FROM keywords k ORDER BY k.query",
                (min_score,),
            ).fetchall()
        return [
            KeywordStats(id=row["id"], query=row["query"], total=row["total"], count=row["count"]) for row in rows
        ]

    def add_keyword(self, query: str) -> int:
        with self._connection() as con:
            con.execute("INSERT OR IGNORE INTO keywords (query) VALUES (?)", (query,))
            row = con.execute("SELECT id FROM keywords WHERE query = ?", (query,)).fetchone()
        return int(row["id"])

    def delete_keyword(self, keyword_id: int) -> list[str]:
        """Remove a keyword and the papers nothing else references; returns the deleted paper ids."""
        with self._connection() as con:
            con.execute("DELETE FROM keywords WHERE id = ?", (keyword_id,))
            con.execute("DELETE FROM paper_keywords WHERE keyword_id = ?", (keyword_id,))
            con.execute("DELETE FROM backfill_done WHERE keyword_id = ?", (keyword_id,))
            orphans = [row[0] for row in con.execute(_ORPHAN_PAPERS)]
            con.execute(
                "DELETE FROM papers WHERE id NOT IN (SELECT paper_id FROM paper_keywords)"
                " AND id NOT IN (SELECT paper_id FROM feedback) AND id NOT IN (SELECT paper_id FROM saved)"
            )
        return orphans

    # ---------- papers ----------

    def list_papers(
        self,
        *,
        keyword_id: int | None,
        query: str,
        limit: int,
        offset: int,
        include_off_topic: bool,
        min_score: int,
    ) -> list[Paper]:
        # Ordered index scan stops at LIMIT/OFFSET; per-row lookups only for the returned page.
        where: list[str] = []
        args: list[object] = []
        if not include_off_topic:
            where.append("p.score >= ?")
            args.append(min_score)
        if keyword_id:
            where.append("p.id IN (SELECT paper_id FROM paper_keywords WHERE keyword_id = ?)")
            args.append(keyword_id)
        if query:
            where.append("(p.title LIKE ? OR p.summary LIKE ?)")
            args += [f"%{query}%", f"%{query}%"]
        sql = (
            _PAPER_SELECT
            + ("WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY p.published DESC LIMIT ? OFFSET ?"
        )
        with self._connection() as con:
            rows = con.execute(sql, [*args, limit, offset]).fetchall()
        return [_row_to_paper(row) for row in rows]

    def papers_by_ids(self, paper_ids: Sequence[str]) -> list[Paper]:
        """Fresh full rows for a page of ranked paper ids (interaction flags included)."""
        unique = list(dict.fromkeys(paper_ids))
        if not unique:
            return []
        placeholders = ",".join("?" for _ in unique)
        with self._connection() as con:
            rows = con.execute(_PAPER_SELECT + f"WHERE p.id IN ({placeholders})", unique).fetchall()
        return [_row_to_paper(row) for row in rows]

    def rank_candidates(self, min_score: int) -> RankInputs:
        """Paper content for ranking: no interaction flags, no author/category JSON parsing."""
        with self._connection() as con:
            candidates = self._candidate_rows(
                con,
                ["(p.score >= ? OR f.vote = 1 OR s.ts IS NOT NULL)", "COALESCE(f.vote, 0) != -1"],
                [min_score],
            )
            downvoted = self._candidate_rows(con, ["f.vote = -1"], [])
        return RankInputs(candidates=candidates, downvoted=downvoted)

    @staticmethod
    def _candidate_rows(
        con: sqlite3.Connection, where: Sequence[str], args: Sequence[object]
    ) -> tuple[Candidate, ...]:
        rows = con.execute(_RANK_SELECT + "WHERE " + " AND ".join(where), args).fetchall()
        keyword_rows = con.execute(
            "SELECT pk.paper_id, k.query FROM paper_keywords pk JOIN keywords k ON k.id = pk.keyword_id"
        ).fetchall()
        keywords: dict[str, list[str]] = {}
        for paper_id, query in keyword_rows:
            keywords.setdefault(paper_id, []).append(query)
        return tuple(
            Candidate(
                id=row["id"],
                title=row["title"] or "",
                summary=row["summary"] or "",
                published=row["published"] or "",
                score=row["score"] or 0,
                keywords=tuple(keywords.get(row["id"], ())),
            )
            for row in rows
        )

    def interactions(self) -> Interactions:
        with self._connection() as con:
            votes = {
                row["paper_id"]: row["vote"]
                for row in con.execute("SELECT paper_id, vote FROM feedback").fetchall()
            }
            saved = frozenset(row[0] for row in con.execute("SELECT paper_id FROM saved"))
            seen = frozenset(row[0] for row in con.execute("SELECT paper_id FROM seen"))
        return Interactions(votes=votes, saved=saved, seen=seen)

    def paper_exists(self, paper_id: str) -> bool:
        with self._connection() as con:
            return con.execute("SELECT 1 FROM papers WHERE id = ?", (paper_id,)).fetchone() is not None

    def insert_paper(self, paper_id: str, seed: PaperSeed, score: int) -> None:
        with self._connection() as con:
            con.execute(
                "INSERT OR IGNORE INTO papers (id, title, summary, authors, published, updated, categories,"
                " fetched_at, score) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    paper_id,
                    seed.title,
                    seed.summary,
                    json.dumps(list(seed.authors)),
                    seed.published,
                    seed.published,
                    json.dumps(list(seed.categories)),
                    time.time(),
                    score,
                ),
            )

    def save_papers(self, papers: Sequence[FetchedPaper], keyword_id: int) -> tuple[int, list[FetchedPaper]]:
        """Insert unseen papers and link them to the keyword: returns (new count, newly inserted papers)."""
        new_count = 0
        inserted: list[FetchedPaper] = []
        now = time.time()
        with self._connection() as con:
            for paper in papers:
                entry = paper.entry
                cursor = con.execute(
                    "INSERT OR IGNORE INTO papers (id, title, summary, authors, published, updated, categories,"
                    " fetched_at, score) VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        entry.id,
                        entry.title,
                        entry.summary,
                        json.dumps(list(entry.authors)),
                        entry.published,
                        entry.updated,
                        json.dumps(list(entry.categories)),
                        now,
                        paper.score,
                    ),
                )
                if cursor.rowcount:
                    new_count += 1
                    inserted.append(paper)
                con.execute("INSERT OR IGNORE INTO paper_keywords VALUES (?,?)", (entry.id, keyword_id))
        return new_count, inserted

    # ---------- interactions ----------

    def set_vote(self, paper_id: str, vote: int) -> None:
        with self._connection() as con:
            if vote:
                con.execute("INSERT OR REPLACE INTO feedback VALUES (?,?,?)", (paper_id, vote, time.time()))
            else:
                con.execute("DELETE FROM feedback WHERE paper_id = ?", (paper_id,))

    def set_saved(self, paper_id: str, *, saved: bool) -> None:
        with self._connection() as con:
            if saved:
                con.execute("INSERT OR IGNORE INTO saved (paper_id, ts) VALUES (?,?)", (paper_id, time.time()))
            else:
                con.execute("DELETE FROM saved WHERE paper_id = ?", (paper_id,))

    def mark_seen(self, paper_id: str) -> bool:
        with self._connection() as con:
            cursor = con.execute(
                "INSERT OR IGNORE INTO seen SELECT id, ? FROM papers WHERE id = ?", (time.time(), paper_id)
            )
            return bool(cursor.rowcount)

    def saved_papers(self, *, read: bool | None) -> list[Paper]:
        where = ["s.ts IS NOT NULL"] + ([] if read is None else ["s.read = ?"])
        args: list[object] = [] if read is None else [int(read)]
        sql = _PAPER_SELECT + "WHERE " + " AND ".join(where) + " ORDER BY s.ts DESC"
        with self._connection() as con:
            rows = con.execute(sql, args).fetchall()
        return [_row_to_paper(row) for row in rows]

    def update_saved(self, paper_id: str, *, read: bool | None, note: str | None) -> None:
        with self._connection() as con:
            if read is not None:
                con.execute("UPDATE saved SET read = ? WHERE paper_id = ?", (int(read), paper_id))
            if note is not None:
                con.execute("UPDATE saved SET note = ? WHERE paper_id = ?", (note, paper_id))

    # ---------- backfill + status ----------

    def backfill_windows_done(self, keyword_id: int) -> set[str]:
        with self._connection() as con:
            rows = con.execute("SELECT window FROM backfill_done WHERE keyword_id = ?", (keyword_id,)).fetchall()
        return {row[0] for row in rows}

    def mark_backfill_window_done(self, keyword_id: int, label: str, count: int) -> None:
        with self._connection() as con:
            con.execute("INSERT OR REPLACE INTO backfill_done VALUES (?,?,?)", (keyword_id, label, count))

    def status_counts(self) -> StatusCounts:
        with self._connection() as con:
            windows = con.execute("SELECT COUNT(*) FROM backfill_done").fetchone()[0]
            keywords = con.execute("SELECT COUNT(*) FROM keywords").fetchone()[0]
            saved, unread = con.execute("SELECT COUNT(*), COALESCE(SUM(read = 0), 0) FROM saved").fetchone()
        return StatusCounts(backfill_windows=windows, keywords=keywords, saved=saved, unread=unread)

    def prefetch_paper_ids(self, min_score: int, limit: int) -> list[str]:
        with self._connection() as con:
            rows = con.execute(
                "SELECT id FROM papers WHERE score >= ? ORDER BY published DESC LIMIT ?", (min_score, limit)
            ).fetchall()
        return [row[0] for row in rows]
