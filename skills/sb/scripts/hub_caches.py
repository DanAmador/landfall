# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The caches agents' tools fill and never empty, cleared once a day by the hub (Supervisor._tidy).

sem keeps one index per folder path in its shared cache and never removes it, so every deleted worktree leaves one.
npx keeps every version of every tool it ran. Only what can be built or downloaded again is ever removed.

    python3 hub_caches.py            # say what a pass would remove; remove nothing
    python3 hub_caches.py --delete   # remove it"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterable

EVERY = 86400  # one pass a day
SEM_NEW = 3600  # an index made this recently may still be being written
SEM_UNNAMED = 7 * 86400  # an index that names no folder goes once nothing wrote it for this long
NPX_UNUSED = 14 * 86400  # an npx tool nobody ran for this long goes; npx downloads it again when asked


def sem_cache_env(repo: str | os.PathLike[str]) -> dict[str, str]:
    """SEM_CACHE_DIR for a linked worktree: `<its git folder>/sem-cache`, so `git worktree remove` or `prune` takes
    sem's index (about 400 MB for a Unity repo, 7 s to rebuild) with the tree. sem's default keeps one per path in
    ~/Library/Caches/sem and never removes it: 376 gone trees once held 70 GB there. A checkout keeps the default.
    Read from the tree's `.git` file (`gitdir: <common>/worktrees/<name>`, which holds `commondir`), not from git."""
    try:
        m = re.match(r"gitdir: *(.+)", (Path(repo) / ".git").read_text(encoding="utf-8").strip())
    except (OSError, UnicodeDecodeError):
        return {}  # a checkout (.git is a folder) or no repo
    own = os.path.realpath(Path(repo) / m.group(1).strip()) if m else ""
    return {"SEM_CACHE_DIR": os.path.join(own, "sem-cache")} if own and os.path.isfile(
        os.path.join(own, "commondir")) else {}  # a submodule's git folder has no commondir: it keeps the default


def find_sem() -> str | None:
    """The `sem` on PATH that finds code names, or None. GNU Parallel installs a `sem` of its own, a link to `parallel`,
    which is on many Linux machines and would run `find` as a job: that one counts as none."""
    sem = shutil.which("sem")
    return None if sem and os.path.basename(os.path.realpath(sem)) == "parallel" else sem


def sem_root() -> Path:
    """Where sem keeps the indexes of folders with no SEM_CACHE_DIR of their own."""
    if os.environ.get("XDG_CACHE_HOME"):
        return Path(os.environ["XDG_CACHE_HOME"]) / "sem" / "repos"
    return Path.home() / ("Library/Caches" if sys.platform == "darwin" else ".cache") / "sem" / "repos"


def _written(paths: Iterable[Path]) -> float:
    """The newest time any of `paths` was written; 0 for none that exist."""
    newest = 0.0
    for p in paths:
        try:
            newest = max(newest, p.lstat().st_mtime)
        except OSError:
            pass
    return newest


def _size(folder: Path) -> int:
    total = 0
    for root, _, files in os.walk(folder):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_blocks * 512
            except OSError:
                pass
    return total


def _pending(index: Path) -> list[Path]:
    """The index's cache.db-wal when it holds writes not yet in cache.db."""
    wal = index / "cache.db-wal"
    try:
        return [wal] if wal.lstat().st_size else []
    except OSError:
        return []


def _indexed_folder(index: Path) -> str | None:
    """The folder a sem index was made from, "" when it names none, None when it cannot be read now."""
    db = index / "cache.db"
    if not db.is_file():
        return ""
    try:
        # immutable: the look itself makes no file beside cache.db, but it would not see pending writes
        how = "mode=ro" if _pending(index) else "mode=ro&immutable=1"
        con = sqlite3.connect("{}?{}".format(db.resolve().as_uri(), how), uri=True, timeout=1)
        try:
            row = con.execute("SELECT value FROM cache_metadata WHERE key = 'repo_root'").fetchone()
        finally:
            con.close()
    except sqlite3.OperationalError as e:
        return "" if "no such table" in str(e) else None
    except sqlite3.Error:
        return None
    return str(row[0]) if row and row[0] else ""


def _gone(folder: str) -> bool:
    """Whether `folder` was deleted. One on a disk that is not plugged in, or that may not be looked at, is not."""
    parts = Path(folder).parts
    if len(parts) > 2 and parts[1] in ("Volumes", "mnt", "media") and not os.path.ismount(os.path.join(*parts[:3])):
        return False
    try:
        os.stat(folder)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def stale_sem(root: Path, now: float) -> list[tuple[Path, str]]:
    """The indexes under `root` to remove, each with why."""
    out: list[tuple[Path, str]] = []
    for index in sorted(root.iterdir()) if root.is_dir() else []:
        if index.is_symlink() or not re.fullmatch(r"[0-9a-f]{16}", index.name) or not index.is_dir():
            continue
        # not the folder's own time, nor an empty cache.db-wal's: a mere reader makes that file
        written = _written([index / "cache.db", index / "index.sem"] + _pending(index)) or index.lstat().st_mtime
        if now - written < SEM_NEW:
            continue
        folder = _indexed_folder(index)
        if folder and _gone(folder):
            out.append((index, "its folder is gone: " + folder))
        elif folder == "" and now - written > SEM_UNNAMED:
            out.append((index, "names no folder, unwritten for a week"))
    return out


def running() -> str | None:
    """The command line of every process, or None when they cannot be listed."""
    try:
        r = subprocess.run(["ps", "-axww", "-o", "args="], capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def stale_npx(root: Path, now: float, commands: str | None) -> list[tuple[Path, str]]:
    """The npx tools under `root` (~/.npm/_npx) unused for NPX_UNUSED that no process runs from."""
    out: list[tuple[Path, str]] = []
    for tool in sorted(root.iterdir()) if commands is not None and root.is_dir() else []:
        if tool.is_symlink() or not re.fullmatch(r"[0-9a-f]{16}", tool.name) or not tool.is_dir():
            continue
        # the folder's own time is the last run: npx makes and removes its lock in there. Read times stay old on macOS
        used = _written([tool, tool / "package.json", tool / "node_modules"])
        if now - used > NPX_UNUSED and "_npx/" + tool.name not in (commands or ""):
            out.append((tool, "an npx tool unused for two weeks"))
    return out


def clean(now: float, delete: bool, log: Callable[[str], None], sem: Path | None = None,
          npx: Path | None = None) -> int:
    """One pass: each stale sem index and npx tool, removed when `delete`. The bytes they hold (or held)."""
    total, count = 0, 0
    found = stale_sem(sem or sem_root(), now) + stale_npx(npx or Path.home() / ".npm" / "_npx", now, running())
    for folder, why in found:
        size = _size(folder)
        if delete:
            shutil.rmtree(folder, ignore_errors=True)
            if folder.exists():
                log("could not remove {} ({})".format(folder, why))
                continue
        else:
            log("{:>7.1f} MB  {}  {}".format(size / 1e6, folder.name, why))
        total, count = total + size, count + 1
    if count or not delete:
        log("{} {} cache folders, {:.2f} GB".format("removed" if delete else "would remove", count, total / 1e9))
    return total


if __name__ == "__main__":
    clean(time.time(), "--delete" in sys.argv[1:], print)
