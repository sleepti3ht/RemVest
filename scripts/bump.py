"""Bump pyproject + Cargo together so bundle version never drifts from PyPI."""

import pathlib
import re
import sys

ver = sys.argv[1]
for path in (pathlib.Path("pyproject.toml"), pathlib.Path("src-tauri/Cargo.toml")):
    text = path.read_text(encoding="utf-8")
    new, n = re.subn(r'(?m)^version = ".*"', f'version = "{ver}"', text, count=1)
    if n != 1:
        raise SystemExit(f"version line not found in {path}")
    path.write_text(new, encoding="utf-8")
print(f"bumped to {ver}; run: pip install -e . ; cd src-tauri ; cargo check")
