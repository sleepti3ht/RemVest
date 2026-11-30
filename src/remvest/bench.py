"""RemVest benchmark: recall@k and latency percentiles on a synthetic fixture.

Isolated: uses a temporary database, never touches user data.
Deterministic: seeded fixture, no network required for fts mode.
"""

from __future__ import annotations

import os
import random
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import config, db, embeddings

# Fixture shape
N_TOPICS = 5
N_PER_TOPIC = 20
TOP_K = 5
N_LATENCY_ITERS = 100
WARMUP_ITERS = 10
RRF_K = 60

# Topic vocabulary: (canonical_words, synonym_words) — synonyms defeat trigram FTS
TOPICS = {
    "rust": {
        "canonical": "The service is written in Rust for performance",
        "synonyms": "The backend language choice favors memory safety and speed",
    },
    "postgres": {
        "canonical": "We use Postgres as the primary database",
        "synonyms": "The relational store for persistent records is PostgreSQL",
    },
    "react": {
        "canonical": "The frontend is built with React",
        "synonyms": "The user interface layer uses a component-based JS framework",
    },
    "ci": {
        "canonical": "CI runs tests on every pull request",
        "synonyms": "Automated pipelines validate changes before merging",
    },
    "auth": {
        "canonical": "Authentication uses OAuth2 with JWT tokens",
        "synonyms": "Login flow delegates to an external identity provider",
    },
}
TOPIC_NAMES = list(TOPICS.keys())


@dataclass
class FixtureEntry:
    project: str
    content: str
    topic: str


@dataclass
class Query:
    text: str
    expected_topic: str


@dataclass
class ModeResult:
    name: str
    recall_at_k: float
    precision_at_k: float
    embed_p50: float
    embed_p95: float
    search_p50: float
    search_p95: float
    search_p99: float
    queries_evaluated: int = 0
    relevant_total: int = 0
    relevant_found: int = 0
    embed_times: list[float] = field(default_factory=list)
    search_times: list[float] = field(default_factory=list)


def _percentile(values: list[float], pct: float) -> float:
    """Linear-interpolation percentile without numpy."""
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    if f == c:
        return s[f]
    return s[f] + (s[c] - s[f]) * (k - f)


def build_fixture(seed: int = 42) -> tuple[list[FixtureEntry], list[Query]]:
    """Deterministic synthetic corpus + queries."""
    rng = random.Random(seed)
    entries: list[FixtureEntry] = []
    for topic in TOPIC_NAMES:
        spec = TOPICS[topic]
        for i in range(N_PER_TOPIC):
            # Mix canonical and synonym phrasings so FTS5 is not perfect
            base = spec["canonical"] if i % 2 == 0 else spec["synonyms"]
            detail = f" (note {i + 1} for {topic})"
            entries.append(
                FixtureEntry(
                    project="bench",
                    content=base + detail,
                    topic=topic,
                )
            )
    rng.shuffle(entries)

    queries: list[Query] = []
    for topic in TOPIC_NAMES:
        spec = TOPICS[topic]
        # 4 queries per topic: 2 lexical (FTS-friendly), 2 semantic (vector-friendly)
        queries.append(
            Query(
                text=spec["canonical"].split(" ")[0] + " " + topic, expected_topic=topic
            )
        )
        queries.append(
            Query(text=topic + " implementation details", expected_topic=topic)
        )
        queries.append(
            Query(
                text=spec["synonyms"].split(" ")[0] + " " + topic, expected_topic=topic
            )
        )
        queries.append(
            Query(text="how do we handle " + topic + " choices", expected_topic=topic)
        )
    return entries, queries


def _seed_db(
    store: db.Store, entries: list[FixtureEntry], settings: config.Settings, embed: bool
) -> None:
    """Insert fixture rows, optionally with vectors."""
    for e in entries:
        vec = None
        if embed and settings.provider != "none":
            try:
                vec = embeddings.embed(e.content, settings)
            except (embeddings.EmbedUnavailable, embeddings.DimMismatch):
                vec = None
        db.save(store, e.content, e.project, "", "bench", vec)


def _eval_mode(
    store: db.Store,
    settings: config.Settings,
    queries: list[Query],
    mode: str,
    use_embed: bool,
) -> ModeResult:
    """Run recall + latency measurement for one mode."""
    res = ModeResult(
        name=mode,
        recall_at_k=0.0,
        precision_at_k=0.0,
        embed_p50=0.0,
        embed_p95=0.0,
        search_p50=0.0,
        search_p95=0.0,
        search_p99=0.0,
    )

    # --- Recall over unique queries ---
    for q in queries:
        vec = None
        if use_embed and settings.provider != "none":
            try:
                vec = embeddings.embed(q.text, settings)
            except (embeddings.EmbedUnavailable, embeddings.DimMismatch):
                vec = None
        if mode == "fts":
            vec = None  # force FTS path
        rows = (
            db.hybrid_search(store, vec, q.text, "bench", TOP_K, k=RRF_K)
            if mode == "hybrid"
            else db.search(store, vec, q.text, "bench", TOP_K)
        )
        relevant = {e.content for e in _entries_for_topic(q.expected_topic)}
        found = sum(1 for r in rows if r["content"] in relevant)
        res.relevant_found += found
        res.relevant_total += min(TOP_K, len(relevant))
        res.queries_evaluated += 1

    # --- Latency: warmup then measure, embed and search separate ---
    sample_q = queries[0]
    for _ in range(WARMUP_ITERS):
        _run_once(store, settings, sample_q, mode, use_embed, res, record=False)
    for _ in range(N_LATENCY_ITERS):
        _run_once(store, settings, sample_q, mode, use_embed, res, record=True)

    if res.relevant_total:
        res.recall_at_k = res.relevant_found / res.relevant_total
        res.precision_at_k = res.relevant_found / (res.queries_evaluated * TOP_K)
    res.embed_p50 = _percentile(res.embed_times, 50)
    res.embed_p95 = _percentile(res.embed_times, 95)
    res.search_p50 = _percentile(res.search_times, 50)
    res.search_p95 = _percentile(res.search_times, 95)
    res.search_p99 = _percentile(res.search_times, 99)
    return res


# Module-level cache so _entries_for_topic works during eval
_FIXTURE_ENTRIES: list[FixtureEntry] = []


def _entries_for_topic(topic: str) -> list[FixtureEntry]:
    return [e for e in _FIXTURE_ENTRIES if e.topic == topic]


def _run_once(
    store: db.Store,
    settings: config.Settings,
    q: Query,
    mode: str,
    use_embed: bool,
    res: ModeResult,
    record: bool,
) -> None:
    vec = None
    if use_embed and settings.provider != "none" and mode != "fts":
        t0 = time.perf_counter()
        try:
            vec = embeddings.embed(q.text, settings)
        except (embeddings.EmbedUnavailable, embeddings.DimMismatch):
            vec = None
        if record and vec is not None:
            res.embed_times.append((time.perf_counter() - t0) * 1000)
    t1 = time.perf_counter()
    if mode == "hybrid":
        db.hybrid_search(store, vec, q.text, "bench", TOP_K, k=RRF_K)
    else:
        db.search(store, vec if mode == "vector" else None, q.text, "bench", TOP_K)
    if record:
        res.search_times.append((time.perf_counter() - t1) * 1000)


def run_bench(
    provider_override: str | None = None, iterations: int = N_LATENCY_ITERS
) -> list[ModeResult]:
    """Execute the benchmark against an isolated temporary DB."""
    global _FIXTURE_ENTRIES
    _FIXTURE_ENTRIES, queries = build_fixture()

    # Isolate: temp dir for the DB, never touch ~/.remvest
    tmpdir = tempfile.mkdtemp(prefix="remvest-bench-")
    db_path = Path(tmpdir) / "bench.db"

    # Force provider via env so config.load() picks it up reproducibly
    prev_provider = os.environ.get("REM_PROVIDER")
    if provider_override:
        os.environ["REM_PROVIDER"] = provider_override
    try:
        settings = config.load(db_override=str(db_path))
        use_embed = settings.provider != "none"

        modes = ["fts"]
        if use_embed:
            modes += ["vector", "hybrid"]

        results: list[ModeResult] = []
        with db.open_store(db_path, settings.model, settings.dim) as store:
            _seed_db(store, _FIXTURE_ENTRIES, settings, embed=use_embed)
            for mode in modes:
                results.append(_eval_mode(store, settings, queries, mode, use_embed))
        return results
    finally:
        if prev_provider is None:
            os.environ.pop("REM_PROVIDER", None)
        else:
            os.environ["REM_PROVIDER"] = prev_provider
        # Cleanup temp DB + WAL/SHM (leak guard)
        for suffix in ("", "-wal", "-shm", "-journal"):
            p = Path(str(db_path) + suffix)
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass
