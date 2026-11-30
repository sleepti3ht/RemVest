from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


class StoreError(RuntimeError): ...


class EmbeddingMismatch(StoreError): ...


MEMORY_DDL = """
CREATE TABLE IF NOT EXISTS memory(
  id INTEGER PRIMARY KEY,
  project TEXT NOT NULL,
  content TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  tags TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'cli',
  embedded INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  UNIQUE(project, content_hash)
);
CREATE INDEX IF NOT EXISTS idx_memory_project ON memory(project, id DESC);
"""

FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
  content, content='memory', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS memory_ai AFTER INSERT ON memory BEGIN
  INSERT INTO memory_fts(rowid, content) VALUES(new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS memory_ad AFTER DELETE ON memory BEGIN
  INSERT INTO memory_fts(memory_fts, rowid, content) VALUES('delete', old.id, old.content);
END;
"""


@dataclass
class Store:
    conn: sqlite3.Connection
    vec_ok: bool
    fts_ok: bool
    dim: int


@contextmanager
def _tx(conn: sqlite3.Connection):
    # BEGIN IMMEDIATE: grabs the write lock up front, kills the init TOCTOU race.
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _load_vec(conn) -> bool:
    try:
        import sqlite_vec

        conn.enable_load_extension(True)
        conn.load_extension(sqlite_vec.loadable_path())
        conn.enable_load_extension(False)
        return True
    except (ImportError, sqlite3.OperationalError, AttributeError):
        return False


@contextmanager
def open_store(path: Path, model: str, dim: int) -> Iterator[Store]:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        for p in ("busy_timeout=5000", "journal_mode=WAL", "synchronous=NORMAL"):
            conn.execute(f"PRAGMA {p}")
        vec_ok = _load_vec(conn)

        conn.execute(
            "CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)"
        )
        with _tx(conn):
            meta = {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM meta")}
            if not meta:
                conn.executemany(
                    "INSERT INTO meta(k,v) VALUES(?,?)",
                    [("schema", "1"), ("model", model), ("dim", str(dim))],
                )
            elif meta["model"] != model or int(meta["dim"]) != dim:
                # Same dim + different model = silent garbage, not an exception. Block it.
                raise EmbeddingMismatch(
                    f"DB built with {meta['model']} ({meta['dim']}d); "
                    f"config wants {model} ({dim}d). Run: rem reindex"
                )

        conn.executescript(MEMORY_DDL)
        fts_ok = True
        try:
            conn.executescript(FTS_DDL)
        except sqlite3.OperationalError:
            fts_ok = False

        if vec_ok:
            # partition key => KNN is pruned per project (pre-filter, not post-filter).
            conn.execute(f"""CREATE VIRTUAL TABLE IF NOT EXISTS memory_vec USING vec0(
                embedding float[{dim}], project TEXT partition key)""")
        yield Store(conn, vec_ok, fts_ok, dim)
    finally:
        conn.close()


def save(
    s: Store,
    content: str,
    project: str,
    tags: str,
    source: str,
    vec: list[float] | None,
) -> tuple[int, bool]:
    content = content.strip()
    if not content:
        raise StoreError("empty content")
    h = hashlib.sha256(content.encode("utf-8")).hexdigest()
    with _tx(s.conn):
        cur = s.conn.execute(
            """INSERT INTO memory(project,content,content_hash,tags,source,embedded)
               VALUES(?,?,?,?,?,?) ON CONFLICT(project,content_hash) DO NOTHING""",
            (project, content, h, tags, source, int(vec is not None and s.vec_ok)),
        )
        if cur.rowcount == 0:
            row = s.conn.execute(
                "SELECT id FROM memory WHERE project=? AND content_hash=?", (project, h)
            ).fetchone()
            return row["id"], False
        mid = cur.lastrowid
        if vec is not None and s.vec_ok:
            from sqlite_vec import serialize_float32

            # Same transaction as the row insert: no orphan vectors on failure.
            s.conn.execute(
                "INSERT INTO memory_vec(rowid,embedding,project) VALUES(?,?,?)",
                (mid, serialize_float32(vec), project),
            )
        return mid, True


def search(
    s: Store, vec: list[float] | None, text: str, project: str, limit: int = 5
) -> list[dict]:
    limit = max(1, min(int(limit), 50))  # hard cap: agent must not ask for 100k
    if s.vec_ok and vec:
        from sqlite_vec import serialize_float32

        k = limit * 4  # headroom; k inlined as validated int
        rows = s.conn.execute(
            f"""
            WITH knn AS (
              SELECT rowid AS id, distance FROM memory_vec
              WHERE embedding MATCH ? AND k = {k} AND project = ?
            )
            SELECT m.id, m.content, m.tags, knn.distance AS score, 'vector' AS mode
            FROM knn JOIN memory m ON m.id = knn.id
            ORDER BY knn.distance LIMIT ?""",
            (serialize_float32(vec), project, limit),
        ).fetchall()
        if rows:
            return [dict(r) for r in rows]
    if s.fts_ok and len(text.strip()) >= 3:
        # Split query into words and use OR for better recall
        words = text.strip().split()
        if len(words) == 1:
            phrase = f'"{words[0].replace(chr(34), chr(34) + chr(34))}"'
        else:
            escaped = [f'"{w.replace(chr(34), chr(34) + chr(34))}"' for w in words]
            phrase = " OR ".join(escaped)

        rows = s.conn.execute(
            """
            SELECT m.id, m.content, m.tags, bm25(memory_fts) AS score, 'fts' AS mode
            FROM memory_fts JOIN memory m ON m.id = memory_fts.rowid
            WHERE memory_fts MATCH ? AND m.project = ?
            ORDER BY score LIMIT ?""",
            (phrase, project, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    return []


def iter_memory(conn, project: str | None = None):
    # Streams. No fetchall() on export: 100k rows must not land in RAM.
    sql = "SELECT id, project, content, tags, created_at FROM memory"
    args: tuple = ()
    if project:
        sql += " WHERE project=?"
        args = (project,)
    yield from conn.execute(sql + " ORDER BY project, id", args)


def find_similar(
    s: Store, vec: list[float], project: str, limit: int = 1
) -> list[dict]:
    """Find most similar entries by L2 distance (vectors must be normalized)."""
    if not s.vec_ok:
        return []
    from sqlite_vec import serialize_float32

    rows = s.conn.execute(
        """
        WITH knn AS (
          SELECT rowid AS id, distance FROM memory_vec
          WHERE embedding MATCH ? AND k = ? AND project = ?
        )
        SELECT m.id, m.content, m.tags, knn.distance AS score
        FROM knn JOIN memory m ON m.id = knn.id
        ORDER BY knn.distance LIMIT ?""",
        (serialize_float32(vec), limit, project, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def hybrid_search(
    s: Store,
    vec: list[float] | None,
    text: str,
    project: str,
    limit: int = 5,
    k: int = 60,
) -> list[dict]:
    """Hybrid search: combine vector KNN and FTS5 via Reciprocal Rank Fusion."""
    limit = max(1, min(int(limit), 50))
    fetch_top = limit * 10

    vec_results = []
    fts_results = []

    # 1. Vector search (if available)
    if s.vec_ok and vec is not None:
        from sqlite_vec import serialize_float32

        rows = s.conn.execute(
            """
            WITH knn AS (
              SELECT rowid AS id, distance FROM memory_vec
              WHERE embedding MATCH ? AND k = ? AND project = ?
            )
            SELECT m.id, m.content, m.tags, knn.distance AS score, 'vector' AS mode
            FROM knn JOIN memory m ON m.id = knn.id
            ORDER BY knn.distance LIMIT ?""",
            (serialize_float32(vec), fetch_top, project, fetch_top),
        ).fetchall()
        vec_results = [dict(r) for r in rows]

    # 2. FTS5 search (if available)
    if s.fts_ok and len(text.strip()) >= 3:
        # Split query into words and use OR for better recall
        words = text.strip().split()
        if len(words) == 1:
            phrase = f'"{words[0].replace(chr(34), chr(34) + chr(34))}"'
        else:
            # Use OR between words: "Rust" OR "performance"
            escaped = [f'"{w.replace(chr(34), chr(34) + chr(34))}"' for w in words]
            phrase = " OR ".join(escaped)

        rows = s.conn.execute(
            """
            SELECT m.id, m.content, m.tags, bm25(memory_fts) AS score, 'fts' AS mode
            FROM memory_fts JOIN memory m ON m.id = memory_fts.rowid
            WHERE memory_fts MATCH ? AND m.project = ?
            ORDER BY score LIMIT ?""",
            (phrase, project, fetch_top),
        ).fetchall()
        fts_results = [dict(r) for r in rows]

    # 3. If only one method available, return it directly
    if not vec_results and not fts_results:
        return []
    if not vec_results:
        return fts_results[:limit]
    if not fts_results:
        return vec_results[:limit]

    # 4. Assign ranks (1-based, lower distance/bm25 = better rank)
    vec_ranks = {r["id"]: rank + 1 for rank, r in enumerate(vec_results)}
    fts_ranks = {r["id"]: rank + 1 for rank, r in enumerate(fts_results)}

    # 5. Build content lookup (use vec_results as primary source)
    content_map = {r["id"]: r for r in vec_results}
    content_map.update({r["id"]: r for r in fts_results})

    # 6. RRF fusion
    all_ids = set(vec_ranks.keys()) | set(fts_ranks.keys())
    fused = []
    for id_ in all_ids:
        vec_rank = vec_ranks.get(id_, fetch_top + 1)  # penalize missing
        fts_rank = fts_ranks.get(id_, fetch_top + 1)
        rrf_score = 1 / (k + vec_rank) + 1 / (k + fts_rank)
        item = content_map[id_].copy()
        item["score"] = rrf_score
        item["mode"] = "hybrid"
        fused.append(item)

    # 7. Sort by RRF score (higher = better) and return top-limit
    fused.sort(key=lambda x: x["score"], reverse=True)
    return fused[:limit]
