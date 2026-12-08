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
  pinned INTEGER NOT NULL DEFAULT 0,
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
CREATE TRIGGER IF NOT EXISTS memory_au AFTER UPDATE OF content ON memory BEGIN
  INSERT INTO memory_fts(memory_fts, rowid, content) VALUES('delete', old.id, old.content);
  INSERT INTO memory_fts(rowid, content) VALUES(new.id, new.content);
END;
"""

SCHEMA_VERSION = 2

# v2: chat sessions live in the SAME database (single source of truth).
# Statement list, not executescript: must run INSIDE the migration transaction.
V2_DDL = [
    """CREATE TABLE IF NOT EXISTS projects(
        name TEXT PRIMARY KEY,
        color TEXT,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
    )""",
    """CREATE TABLE IF NOT EXISTS sessions(
        id TEXT PRIMARY KEY,
        project TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT 'New conversation',
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
    )""",
    "CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project, created_at DESC)",
    """CREATE TABLE IF NOT EXISTS messages(
        id INTEGER PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK(role IN ('user','assistant')),
        content TEXT NOT NULL,
        injected INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
    )""",
    "CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id)",
]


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
def write_tx(s: Store):
    """WAL-safe write transaction: take the write lock before any read snapshot."""
    s.conn.execute("BEGIN IMMEDIATE")
    try:
        yield s.conn
        s.conn.commit()
    except BaseException:
        s.conn.rollback()
        raise


@contextmanager
def open_store(path: Path, model: str, dim: int) -> Iterator[Store]:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        for p in (
            "busy_timeout=5000",
            "journal_mode=WAL",
            "synchronous=NORMAL",
            "foreign_keys=ON",
        ):
            conn.execute(f"PRAGMA {p}")
        vec_ok = _load_vec(conn)

        conn.execute(
            "CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)"
        )
        conn.executescript(MEMORY_DDL)  # idempotent; fresh DBs get the full v2 shape

        # BEGIN IMMEDIATE: grabs the write lock up front. CLI + daemon first-run
        # race is serialized here; ALTER + DDL + meta bump commit atomically.
        with _tx(conn):
            meta = {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM meta")}
            if not meta:
                conn.executemany(
                    "INSERT INTO meta(k,v) VALUES(?,?)",
                    [
                        ("schema", str(SCHEMA_VERSION)),
                        ("model", model),
                        ("dim", str(dim)),
                    ],
                )
            else:
                if meta["model"] != model or int(meta["dim"]) != dim:
                    raise EmbeddingMismatch(
                        f"DB built with {meta['model']} ({meta['dim']}d); "
                        f"config wants {model} ({dim}d). Run: remv reindex"
                    )
                ver = int(meta.get("schema", "1"))
                if ver > SCHEMA_VERSION:
                    raise StoreError(
                        f"DB schema v{ver} > supported v{SCHEMA_VERSION}; upgrade remvest"
                    )
                if ver < 2:
                    conn.execute(
                        "ALTER TABLE memory ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0"
                    )
            for stmt in V2_DDL:
                conn.execute(stmt)
            conn.execute(
                "INSERT OR REPLACE INTO meta(k,v) VALUES('schema',?)",
                (str(SCHEMA_VERSION),),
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


def get_memory(s: Store, mid: int) -> dict | None:
    row = s.conn.execute("SELECT * FROM memory WHERE id=?", (mid,)).fetchone()
    return dict(row) if row else None


def list_memories(
    s: Store, project: str | None = None, before: int | None = None, limit: int = 50
) -> tuple[list[dict], int | None]:
    limit = max(1, min(int(limit), 200))
    sql = "SELECT id, project, content, tags, pinned, created_at FROM memory WHERE 1=1"
    args: list = []
    if project:
        sql += " AND project=?"
        args.append(project)
    if before:
        sql += " AND id<?"
        args.append(before)
    rows = s.conn.execute(
        sql + " ORDER BY id DESC LIMIT ?", (*args, limit + 1)
    ).fetchall()
    has_more = len(rows) > limit
    items = [dict(r) for r in rows[:limit]]
    return items, (items[-1]["id"] if has_more and items else None)


def update_memory(
    s: Store,
    mid: int,
    *,
    content: str | None = None,
    tags: str | None = None,
    project: str | None = None,
    pinned: bool | None = None,
    vec: list[float] | None = None,
    reembed: bool = False,
) -> dict:
    import hashlib

    with _tx(s.conn):
        row = s.conn.execute("SELECT * FROM memory WHERE id=?", (mid,)).fetchone()
        if row is None:
            raise StoreError(f"memory #{mid} not found")
        c = content if content is not None else row["content"]
        p = project if project is not None else row["project"]
        h = hashlib.sha256(c.encode("utf-8")).hexdigest()
        embedded = row["embedded"]
        try:
            if reembed:
                embedded = int(vec is not None and s.vec_ok)
                if s.vec_ok:
                    s.conn.execute("DELETE FROM memory_vec WHERE rowid=?", (mid,))
                    if vec is not None:
                        from sqlite_vec import serialize_float32

                        s.conn.execute(
                            "INSERT INTO memory_vec(rowid,embedding,project) VALUES(?,?,?)",
                            (mid, serialize_float32(vec), p),
                        )
            if p != row["project"] and s.vec_ok and not reembed:
                blob = s.conn.execute(
                    "SELECT embedding FROM memory_vec WHERE rowid=?", (mid,)
                ).fetchone()
                s.conn.execute("DELETE FROM memory_vec WHERE rowid=?", (mid,))
                if blob is not None:
                    s.conn.execute(
                        "INSERT INTO memory_vec(rowid,embedding,project) VALUES(?,?,?)",
                        (mid, blob[0], p),
                    )
            s.conn.execute(
                "UPDATE memory SET content=?, content_hash=?, project=?, tags=?, pinned=?, embedded=? WHERE id=?",
                (
                    c,
                    h,
                    p,
                    tags if tags is not None else row["tags"],
                    int(pinned) if pinned is not None else row["pinned"],
                    embedded,
                    mid,
                ),
            )
        except sqlite3.IntegrityError as e:
            raise StoreError("duplicate content in project") from e
    return get_memory(s, mid)


def delete_memories(s: Store, ids: list[int]) -> int:
    ids = ids[:500]  # hard cap: no unbounded IN(...)
    if not ids:
        return 0
    ph = ",".join("?" * len(ids))
    with _tx(s.conn):
        n = s.conn.execute(
            f"SELECT COUNT(*) FROM memory WHERE id IN ({ph})", ids
        ).fetchone()[0]
        s.conn.execute(f"DELETE FROM memory WHERE id IN ({ph})", ids)
        if s.vec_ok:
            for i in ids:
                s.conn.execute("DELETE FROM memory_vec WHERE rowid=?", (i,))
    return n


def list_projects(s: Store) -> list[dict]:
    known = {
        r["name"]: dict(r)
        for r in s.conn.execute("SELECT name, color, created_at FROM projects")
    }
    counts = {
        r["project"]: r["n"]
        for r in s.conn.execute(
            "SELECT project, COUNT(*) AS n FROM memory GROUP BY project"
        )
    }
    for name in counts:  # legacy projects predating the projects table
        known.setdefault(name, {"name": name, "color": None, "created_at": None})
    out = [
        {"name": k, "color": v["color"], "n": counts.get(k, 0)}
        for k, v in known.items()
    ]
    return sorted(out, key=lambda x: (-x["n"], x["name"]))


def create_project(s: Store, name: str, color: str | None = None) -> bool:
    name = name.strip()
    if not name or "\n" in name or len(name) > 80:
        raise StoreError("invalid project name")
    with _tx(s.conn):
        cur = s.conn.execute(
            "INSERT OR IGNORE INTO projects(name,color) VALUES(?,?)", (name, color)
        )
        return cur.rowcount > 0


def create_session(
    s: Store, project: str, title: str | None = None, sid: str | None = None
) -> dict:
    import uuid

    sid = sid or uuid.uuid4().hex
    with _tx(s.conn):
        s.conn.execute(
            "INSERT INTO sessions(id,project,title) VALUES(?,?,?)",
            (sid, project, title or "New conversation"),
        )
    return {"id": sid, "project": project, "title": title or "New conversation"}


def list_sessions(s: Store, project: str | None = None) -> list[dict]:
    sql = "SELECT id, project, title, created_at FROM sessions"
    args: tuple = ()
    if project:
        sql += " WHERE project=?"
        args = (project,)
    return [
        dict(r)
        for r in s.conn.execute(sql + " ORDER BY created_at DESC LIMIT 200", args)
    ]


def rename_session(s: Store, sid: str, title: str) -> None:
    with _tx(s.conn):
        cur = s.conn.execute(
            "UPDATE sessions SET title=? WHERE id=?", (title[:120], sid)
        )
        if cur.rowcount == 0:
            raise StoreError("session not found")


def delete_session(s: Store, sid: str) -> None:
    with _tx(s.conn):  # messages cascade via FK
        s.conn.execute("DELETE FROM sessions WHERE id=?", (sid,))


def append_message(
    s: Store, sid: str, role: str, content: str, injected: int = 0
) -> dict:
    if role not in ("user", "assistant"):
        raise StoreError("role must be user or assistant")
    try:
        with _tx(s.conn):
            cur = s.conn.execute(
                "INSERT INTO messages(session_id,role,content,injected) VALUES(?,?,?,?)",
                (sid, role, content, injected),
            )
            return {"id": cur.lastrowid, "session_id": sid, "role": role}
    except sqlite3.IntegrityError as e:
        raise StoreError("session not found") from e


def list_messages(
    s: Store, sid: str, before: int | None = None, limit: int = 50
) -> tuple[list[dict], int | None]:
    limit = max(1, min(int(limit), 200))
    sql = "SELECT id, role, content, injected, created_at FROM messages WHERE session_id=?"
    args: list = [sid]
    if before:
        sql += " AND id<?"
        args.append(before)
    rows = s.conn.execute(
        sql + " ORDER BY id DESC LIMIT ?", (*args, limit + 1)
    ).fetchall()
    has_more = len(rows) > limit
    items = [dict(r) for r in rows[:limit]][::-1]  # ascending for display
    return items, (items[0]["id"] if has_more and items else None)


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
            SELECT m.id, m.content, m.tags, m.created_at, knn.distance AS score, 'vector' AS mode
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
            SELECT m.id, m.content, m.tags, m.created_at, bm25(memory_fts) AS score, 'fts' AS mode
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


def get_session(s: Store, sid: str) -> dict | None:
    row = s.conn.execute(
        "SELECT id, project, title, created_at FROM sessions WHERE id=?", (sid,)
    ).fetchone()
    return dict(row) if row else None


def append_message_at(
    db_path, sid: str, role: str, content: str, injected: int = 0
) -> int:
    """Worker-thread-safe append: own short-lived connection (WAL + busy_timeout)."""
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "INSERT INTO messages(session_id,role,content,injected) VALUES(?,?,?,?)",
            (sid, role, content, injected),
        )
        conn.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError as e:
        raise StoreError("session not found") from e
    finally:
        conn.close()


def delete_project(s: Store, name: str) -> dict:
    """Cascade-delete a project's brain: facts, vectors, sessions, messages."""
    with write_tx(s):
        known = {r[0] for r in s.conn.execute("SELECT name FROM projects")}
        known |= {r[0] for r in s.conn.execute("SELECT DISTINCT project FROM memory")}
        if name not in known:
            raise StoreError("unknown project")
        if len(known) <= 1:
            raise StoreError("keep at least one project")
        n_mem = s.conn.execute(
            "SELECT COUNT(*) FROM memory WHERE project=?", (name,)
        ).fetchone()[0]
        n_sess = s.conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE project=?", (name,)
        ).fetchone()[0]
        vec_ids = s.conn.execute(
            "SELECT id FROM memory WHERE project=?", (name,)
        ).fetchall()
        for (mid,) in vec_ids:
            s.conn.execute("DELETE FROM memory_vec WHERE rowid=?", (mid,))
        s.conn.execute("DELETE FROM memory WHERE project=?", (name,))
        sess_ids = s.conn.execute(
            "SELECT id FROM sessions WHERE project=?", (name,)
        ).fetchall()
        for (sid,) in sess_ids:
            s.conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
        s.conn.execute("DELETE FROM sessions WHERE project=?", (name,))
        s.conn.execute("DELETE FROM projects WHERE name=?", (name,))
    return {"memories": n_mem, "sessions": n_sess}
