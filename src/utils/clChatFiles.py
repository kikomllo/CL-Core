"""The project's files, for the Claude chat's `@file` mentions: what the composer offers after an "@".

`git ls-files` is the list (tracked and not-ignored files, so models/, the venvs and node_modules never show up); a folder that is not a
git checkout falls back to a walk that skips the usual heavy folders. The list is cached for a minute (typing "@" must not run git on every
key) and matching is a plain, ranked substring search: no fuzzy scoring, so the same text always gives the same order."""
import os
import subprocess
import time
from typing import Callable, List, Optional

CACHE_S = 60
MAX_FILES = 20000
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "models", "__pycache__", "data", "logs", "outputs", ".pytest_cache"}


def list_files(root: str, run: Callable = subprocess.run) -> List[str]:
    """Paths relative to `root`, forward slashes, sorted."""
    try:
        out = run(["git", "-C", root, "ls-files", "--cached", "--others", "--exclude-standard"], capture_output=True, text=True, timeout=10,
                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), encoding="utf-8", errors="replace")
        if out.returncode == 0 and out.stdout.strip():
            return sorted(set(p for p in out.stdout.splitlines() if p and os.path.exists(os.path.join(root, p))))[:MAX_FILES]
    except (OSError, subprocess.SubprocessError):
        pass
    found: List[str] = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in files:
            found.append(os.path.relpath(os.path.join(base, name), root).replace(os.sep, "/"))
            if len(found) >= MAX_FILES:
                return sorted(found)
    return sorted(found)


def match(files: List[str], query: str, limit: int = 30) -> List[str]:
    """The files for what was typed after the "@": a name that starts with it first, then a name containing it, then a path containing it."""
    q = query.strip().lower().replace("\\", "/")
    if not q:
        return files[:limit]
    ranked = []
    for path in files:
        low = path.lower()
        name = low.rsplit("/", 1)[-1]
        if name.startswith(q):
            rank = 0
        elif q in name:
            rank = 1
        elif q in low:
            rank = 2
        else:
            continue
        ranked.append((rank, len(path), path))
    return [p for _, _, p in sorted(ranked)[:limit]]


class FileIndex:
    """`list_files` cached for CACHE_S seconds."""

    def __init__(self, root: str, lister: Callable[[str], List[str]] = list_files, clock: Callable[[], float] = time.monotonic):
        self.root, self._lister, self._clock = root, lister, clock
        self._files: Optional[List[str]] = None
        self._at = 0.0

    def find(self, query: str, limit: int = 30) -> List[str]:
        now = self._clock()
        if self._files is None or now - self._at > CACHE_S:
            self._files, self._at = self._lister(self.root), now
        return match(self._files, query, limit)
