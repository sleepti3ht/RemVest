"""End-to-end smoke for the resident daemon. Isolated REM_HOME, never user data.

Includes the critical regression: an existing v1 database must migrate to v2
atomically, keeping data and gaining the pinned column.
"""

import itertools
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

IDS = itertools.count(1)


def rpc(proc, method, params=None, expect_error=None):
    rid = next(IDS)
    proc.stdin.write(
        json.dumps(
            {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
        )
        + "\n"
    )
    proc.stdin.flush()
    resp = json.loads(proc.stdout.readline())
    assert resp["id"] == rid, f"id mismatch: {resp}"
    if expect_error is not None:
        assert "error" in resp and resp["error"]["code"] == expect_error, resp
        return resp["error"]
    assert "result" in resp, resp
    return resp["result"]


def make_v1_db(path: Path):
    conn = sqlite3.connect(str(path))
    conn.executescript("""
    CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
    INSERT INTO meta VALUES('schema','1'),('model','nomic-embed-text'),('dim','768');
    CREATE TABLE memory(
      id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL DEFAULT 'default',
      content TEXT NOT NULL, content_hash TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '',
      source TEXT NOT NULL DEFAULT 'cli', embedded INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
      UNIQUE(project, content_hash));
    INSERT INTO memory(project,content,content_hash)
      VALUES('legacy','v1 fact survives migration','deadbeef');
    """)
    # Realistic v1: FTS existed since v0.1 and the row was indexed by triggers.
    conn.executescript("""
    CREATE VIRTUAL TABLE memory_fts USING fts5(
      content, content='memory', content_rowid='id', tokenize='trigram');
    INSERT INTO memory_fts(rowid, content) SELECT id, content FROM memory;
    """)
    conn.commit()
    conn.close()


def main():
    tmp = tempfile.mkdtemp(prefix="remvest-daemon-smoke-")
    make_v1_db(Path(tmp) / "memory.db")  # start from a REAL v1 database
    env = {**os.environ, "REM_HOME": tmp, "REM_PROVIDER": "none"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "remvest.daemon"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        p = rpc(proc, "ping")
        assert p["schema"] == 2, p
        print("ok ping + migration:", p["version"], "schema", p["schema"])

        legacy = rpc(proc, "memory.list", {"project": "legacy"})
        assert legacy["items"][0]["pinned"] == 0, legacy
        print("ok v1 data intact, pinned column added")

        found = rpc(proc, "memory.search", {"query": "migration", "project": "legacy"})
        assert found["items"] and found["items"][0]["mode"] == "fts", found
        print("ok fts search on migrated db")

        rpc(proc, "project.create", {"name": "smoke", "color": "#22d3ee"})
        s = rpc(
            proc,
            "memory.save",
            {"content": "daemon smoke fact about Rust", "project": "smoke"},
        )
        assert s["created"], s
        mid = s["id"]
        dup = rpc(
            proc,
            "memory.save",
            {"content": "daemon smoke fact about Rust", "project": "smoke"},
        )
        assert not dup["created"], dup
        print("ok save + hash dedup")
        b1 = rpc(
            proc, "memory.save", {"content": "bulk vec probe one", "project": "smoke"}
        )["id"]
        b2 = rpc(
            proc, "memory.save", {"content": "bulk vec probe two", "project": "smoke"}
        )["id"]
        b3 = rpc(
            proc, "memory.save", {"content": "bulk vec probe three", "project": "smoke"}
        )["id"]
        rpc(proc, "memory.delete", {"ids": [b1, b2, b3]})
        left = {
            it["id"] for it in rpc(proc, "memory.list", {"project": "smoke"})["items"]
        }
        assert not left & {b1, b2, b3}, left
        print("ok bulk delete with vec rows")
        rpc(proc, "memory.pin", {"id": mid, "pinned": True})
        rpc(proc, "memory.update", {"id": mid, "tags": "smoke,daemon"})
        item = rpc(proc, "memory.list", {"project": "smoke"})["items"][0]
        assert item["pinned"] == 1 and item["tags"] == "smoke,daemon", item
        print("ok pin + update")

        sess = rpc(proc, "session.create", {"project": "smoke"})["session"]
        rpc(
            proc,
            "session.append",
            {"session_id": sess["id"], "role": "user", "content": "hello brain"},
        )
        rpc(
            proc,
            "session.append",
            {
                "session_id": sess["id"],
                "role": "assistant",
                "content": "hi",
                "injected": 1,
            },
        )
        msgs = rpc(proc, "session.messages", {"session_id": sess["id"]})
        assert len(msgs["items"]) == 2 and msgs["items"][0]["role"] == "user", msgs
        rpc(proc, "session.rename", {"id": sess["id"], "title": "Smoke chat"})
        print("ok sessions + messages")
        rpc(proc, "project.create", {"name": "tmp-del"})
        rpc(proc, "memory.save", {"content": "tmp fact", "project": "tmp-del"})
        rpc(proc, "session.create", {"project": "tmp-del"})
        d = rpc(proc, "project.delete", {"name": "tmp-del"})
        assert d["memories"] == 1 and d["sessions"] == 1, d
        assert rpc(proc, "memory.list", {"project": "tmp-del"})["items"] == []
        print("ok project delete cascade")
        mcp_proc = subprocess.Popen(
            [sys.executable, "-c", "from remvest.mcp_server import main; main()"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=env,
        )
        killer = threading.Timer(20.0, mcp_proc.kill)
        killer.start()
        for payload in (
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}',
            '{"jsonrpc":"2.0","method":"notifications/initialized"}',
            '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}',
            '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"save_memory","arguments":{"content":"smoke secret AKIAIOSFODNN7EXAMPLE","project":"smoke"}}}',
        ):
            mcp_proc.stdin.write(payload + "\n")
        mcp_proc.stdin.flush()  # stdin stays open: EOF cancels in-flight tool tasks
        names, refused = set(), False
        for line in mcp_proc.stdout:
            msg = json.loads(line)
            if msg.get("id") == 2:
                names = {t["name"] for t in msg["result"]["tools"]}
            if msg.get("id") == 3:
                refused = '"ok": false' in line or '"ok":false' in line
            if names and refused:
                break
        killer.cancel()
        mcp_proc.stdin.close()
        mcp_proc.wait(timeout=10)
        assert names == {"save_memory", "search_memory", "list_projects"}, names
        assert refused, "MCP save must refuse credential-like content"
        print("ok mcp surface + credential gate")
        rpc(proc, "memory.save", {"content": "sk-" + "A" * 30}, expect_error=1001)
        rpc(proc, "no.such.method", {}, expect_error=-32601)
        cfg = rpc(proc, "config.get")
        assert "api_key" not in cfg and cfg["provider"] == "none", cfg
        print("ok secret gate + error codes + masked config")
        rpc(proc, "config.set", {"theme": "solarized"})
        assert rpc(proc, "config.get")["theme"] == "solarized"
        rpc(proc, "config.set", {"theme": "paper"})
        rpc(proc, "config.set", {"theme": "neon"}, expect_error=-32602)
        print("ok theme roundtrip + validation via config rpc")
        rpc(proc, "memory.delete", {"ids": [mid]})
        rpc(proc, "session.delete", {"id": sess["id"]})
        rpc(
            proc,
            "config.set",
            {"chat_model": "llama3.2", "temperature": 0.3, "top_k": 6, "inject": False},
        )
        c2 = rpc(proc, "config.get")
        assert c2["top_k"] == 6 and c2["inject"] is False, c2
        rpc(proc, "config.set", {"temperature": 5}, expect_error=-32602)
        rpc(
            proc,
            "chat.send",
            {"session_id": "nope", "text": "hi", "project": "smoke"},
            expect_error=1003,
        )
        rpc(proc, "chat.cancel", {"stream_id": "deadbeef"}, expect_error=1000)
        print("ok chat config roundtrip + no-provider and cancel error paths")
        assert rpc(proc, "session.messages", {"session_id": sess["id"]})["items"] == []
        print("ok delete + cascade")
    finally:
        proc.stdin.close()
        try:
            code = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise AssertionError("daemon did not exit on stdin EOF")
        err = proc.stderr.read()
        assert code == 0, f"exit {code}\n{err}"
    print("\nall daemon smoke tests passed (graceful shutdown on EOF)")


if __name__ == "__main__":
    main()
