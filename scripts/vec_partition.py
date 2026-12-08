"""Print memory vs memory_vec partition for a fact (loads sqlite-vec extension)."""

import sqlite3
import sys
from pathlib import Path

import sqlite_vec

content = sys.argv[1] if len(sys.argv) > 1 else "partition move probe fact"
conn = sqlite3.connect(str(Path.home() / ".remvest" / "memory.db"))
conn.enable_load_extension(True)
conn.load_extension(sqlite_vec.loadable_path())
conn.enable_load_extension(False)
rows = conn.execute(
    "SELECT id, project FROM memory WHERE content=?", (content,)
).fetchall()
if not rows:
    sys.exit("fact not found")
for mid, proj in rows:
    vec = conn.execute(
        "SELECT project FROM memory_vec WHERE rowid=?", (mid,)
    ).fetchone()
    print(f"#{mid} memory.project={proj} memory_vec.project={vec[0] if vec else None}")
