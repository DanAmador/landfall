# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Old runs' logs, pictures and videos, moved out of the vault once a day by the hub (Supervisor._tidy): Obsidian reads
every file of its vault, and a week of runs leaves about 2 GB of logs.

They go to "<vault> Runs", beside the vault, in the same layout (sbruns.moved); History looks there too. The owner turns
this on by making that folder: without it nothing moves. Only a run quiet for QUIET that no queued ticket uses is touched,
and a file that a note shows or links, or that a ticket or any note outside the runs names, stays where it is; the line
the hub itself writes in every ticket ("its log: <path>") does not count, or no log would ever move. Each move is
written to moves.jsonl in that folder before it is made; when the last line there puts a file back, the owner undid the
moves and the daily pass stops.

    python3 hub_runfiles.py          # say what a pass would move; move nothing
    python3 hub_runfiles.py --move   # move it (the queue's own runs are read from the hub's state file)"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.parse
from collections import defaultdict
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

import sbruns

EVERY = 86400  # one pass a day
QUIET = 7 * 86400  # a run with a file newer than this is left alone
LOG = "moves.jsonl"
UNDONE = ("back", "unlink")
MOVES = (".log", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".mov", ".webm", ".m4a", ".wav", ".aiff")
NOTES = (".md", ".canvas", ".base", ".html")
WIKI = re.compile(r"\[\[([^\]\n|#]+)")
LINK = re.compile(r"\]\(<?((?:[^()<>\n]|\([^()\n]*\))+?)>?(?:\s+\"[^\"\n]*\")?\)|^\s*\[[^\]\n]+\]:\s*<?([^>\n]+?)>?\s*$", re.M)
HTML = re.compile(r"(?:src|href|poster)=[\"']([^\"']+)[\"']|url\([\"']?([^\"')]+)")
CANVAS = re.compile(r'"file"\s*:\s*"([^"]+)"')
OWN = re.compile(r"\b[Ll]og: `?/[^\n]*?/runs/[^\n]*?/\d+[\w-]*\.log`?")  # what the hub writes in every ticket it ran: nobody's pick
ENDS = r"[\s`\"'()\[\]<>|,;*]"  # what ends a file's name in plain text; one that holds any is looked for as it is
NAMED = re.compile(r"[^" + ENDS[1:-1] + r"]{1,250}\.(?:" + "|".join(x[1:] for x in MOVES) + r")\b", re.I)


def runs_folder(vault: Path) -> Path:
    there = sbruns.moved(vault, vault)
    assert there is not None
    return there


def on(vault: Path) -> bool:
    """Whether the daily pass may move files: the folder exists, and the last thing done there was no undo."""
    there = runs_folder(vault)
    if not (vault.is_dir() and there.is_dir()):
        return False
    try:
        lines = (there / LOG).read_text(encoding="utf-8").splitlines()
    except OSError:
        return True  # nothing moved yet
    for line in reversed(lines):
        try:
            return json.loads(line).get("do") not in UNDONE
        except ValueError:  # cut off by a crash: nothing was moved for it
            continue
    return True


def _run_of(f: str) -> str | None:
    """The run folder of a vault path (wayfinder/<project>/runs/<run>), or None for one in no run."""
    p = f.split("/")
    if p[0] != "wayfinder" or "runs" not in p:
        return None
    i = p.index("runs")
    return "/".join(p[:i + 2]) if len(p) > i + 2 else None


def _walk(vault: Path) -> dict[str, tuple[int, float]]:
    """{path in the vault: (size, mtime)} of every file, hidden folders at the top aside."""
    out: dict[str, tuple[int, float]] = {}
    for d, ds, fs in os.walk(vault):
        if d == str(vault):
            ds[:] = [x for x in ds if not x.startswith(".")]
        for f in fs:
            p = os.path.join(d, f)
            try:
                s = os.lstat(p)
            except OSError:
                continue
            out[os.path.relpath(p, vault)] = (s.st_size, s.st_mtime)
    return out


def _used(vault: Path, files: Collection[str], maybe: Collection[str], notes: Collection[str]) -> set[str]:
    """Those of `maybe` that one of `notes` shows or links, or, being outside the runs, names in its text."""
    low = {f.lower(): f for f in files}
    by_name: dict[str, list[str]] = defaultdict(list)
    for f in maybe:
        by_name[os.path.basename(f).lower()].append(f)
    want, found = set(maybe), set()
    odd = [n for n in by_name if re.search(ENDS, n)]

    def look(said: str, note: str) -> None:
        t = urllib.parse.unquote(said.strip().rstrip("\\"))
        if "wayfinder/" in t:  # a whole path, a file:// or obsidian:// link: what comes before is the vault, spaces and all
            t = t[t.index("wayfinder/"):]
        t = t.split("#")[0].split("?")[0]
        if "://" in t or os.path.basename(t).lower() not in by_name:
            return
        for c in (os.path.normpath(os.path.join(os.path.dirname(note), t)), os.path.normpath(t)):
            if c.lower() in low:
                found.add(low[c.lower()])
                return
        t = os.path.normpath(t).lower()
        end = "/" + (t[t.rindex("runs/"):] if "runs/" in t else t).lstrip("/")  # as Obsidian finds it: by the end of its path
        found.update(f for f in by_name[os.path.basename(end)] if f.lower().endswith(end))

    for note in notes:
        try:
            text = (vault / note).read_text(encoding="utf-8", errors="replace")  # one that cannot be read: nothing moves today
        except FileNotFoundError:  # moved since the walk, as a closed ticket is: read at its new place (plan's second walk)
            continue
        said = WIKI.findall(text) + [a or b for a, b in LINK.findall(text) + HTML.findall(text)]
        if note.endswith(".canvas"):
            said += CANVAS.findall(text)
        if not note.endswith(".html") and _run_of(note) is None:
            text = OWN.sub("", text)
            said += NAMED.findall(text)
            plain = urllib.parse.unquote(text).lower() if odd else ""
            for n in odd:
                if n in plain:
                    found.update(by_name[n])
        for s in said:
            look(s, note)
    return found & want


def plan(vault: Path, now: float, busy: Collection[str]) -> dict[str, list[tuple[str, int]]]:
    """{run folder: [(file, size)]} of what may move. `busy`: the run folders the queue's unfinished items use."""
    files = _walk(vault)
    newest: dict[str, float] = defaultdict(float)
    for f, (_, at) in files.items():
        run = _run_of(f)
        if run:
            newest[run] = max(newest[run], at)
    maybe: list[tuple[str, str]] = []
    for f in files:
        run = _run_of(f)
        if run and f.lower().endswith(MOVES) and run not in busy and now - newest[run] >= QUIET:
            maybe.append((run, f))
    names = [f for _, f in maybe]
    stays = _used(vault, files, names, [f for f in files if f.endswith(NOTES)]) if maybe else set()
    if maybe:  # reading a big vault takes minutes: the notes written meanwhile are read as well
        after = _walk(vault)
        stays |= _used(vault, files, names, [f for f, is_ in after.items() if f.endswith(NOTES) and is_ != files.get(f)])
    out: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for run, f in sorted(maybe):
        if f not in stays:
            out[run].append((f, files[f][0]))
    return dict(out)


def _record(there: Path, **d: Any) -> None:
    """One line of moves.jsonl, on disk before the move it tells of."""
    log = there / LOG
    with open(log, "ab") as f:
        was = f.tell()
        try:
            f.write((json.dumps({"at": time.time(), **d}) + "\n").encode())
            f.flush()
            os.fsync(f.fileno())
        except OSError:  # a full disk: no half line may stay for the next one to be glued to
            os.truncate(log, was)
            raise


def _link(vault: Path, there: Path, run: str, newest: int) -> None:
    """One link to the run's moved files: at the end of its own note, which keeps its time, else in a small note of its
    own, as old as the `newest` file moved (ns): the run stays as quiet as it was."""
    url = "file://" + urllib.parse.quote(str(there / run) + "/")
    link = "[Logs, pictures and videos of this run]({})\n".format(url)
    own, small = vault / run / (Path(run).name + ".md"), vault / run / "run-files.md"
    if any(p.is_file() and url in p.read_text(encoding="utf-8", errors="replace") for p in (own, small)):
        return
    new = not own.is_file()
    note = small if new else own
    was = newest if new else own.stat().st_mtime_ns
    if new:
        text = "# Files of this run\n\nMoved out of the vault, in the same layout. The link opens on this Mac only.\n\n" + link
    else:
        with open(own, encoding="utf-8", newline="") as f:
            ends = f.read().endswith("\n")
        text = ("" if ends else "\n") + "\n## Files moved out of the vault\n\n" + link
    _record(there, file=str(note.relative_to(vault)), do="link", new=new, text=text)
    with open(note, "x" if new else "a", encoding="utf-8", newline="") as f:
        f.write(text)
    os.utime(note, ns=(was, was))


def busy_runs(vault: Path) -> set[str]:
    """The run folders the queue's unfinished items use, from the hub's state file; one that cannot be read raises, so
    nothing moves."""
    state = Path(os.environ.get("SB_HUB_HOME") or Path.home() / ".sb-hub") / "state.json"
    items = json.loads(state.read_text(encoding="utf-8"))["queue"]["items"]
    return {os.path.relpath(i["run"], vault) for i in items if i.get("run") and i.get("state") not in ("done", "failed", "skipped")}


def move(vault: Path, todo: dict[str, list[tuple[str, int]]], busy: Callable[[], Collection[str]]) -> tuple[int, int]:
    """(files, bytes) moved. A run the queue took up since the plan (`busy`, asked before each) is left, and so is a file
    that changed since or that is at the new place already."""
    there, n, size = runs_folder(vault), 0, 0
    for run, files in todo.items():
        if run in busy():
            continue
        newest = 0
        for f, was in files:
            a, b = vault / f, there / f
            if a.is_symlink() or not a.is_file() or a.stat().st_size != was or b.exists():
                continue
            b.parent.mkdir(parents=True, exist_ok=True)
            _record(there, file=f, size=was, do="move")
            newest = max(newest, a.stat().st_mtime_ns)
            os.rename(a, b)  # one disk only: across two it raises, and nothing is lost
            n, size = n + 1, size + was
        if newest:
            _link(vault, there, run, newest)
    return n, size


def main(argv: list[str]) -> int:
    vault = Path(os.environ.get("SB_VAULT") or Path.home() / "Documents" / "Second Brain")
    if not on(vault):
        print("off: {} is missing, or its last moves were undone".format(runs_folder(vault)))
        return 0
    todo = plan(vault, time.time(), busy_runs(vault))
    if "--move" in argv:
        n, size = move(vault, todo, lambda: busy_runs(vault))
        print("moved {} files, {:.0f} MB, of {} runs".format(n, size / 1e6, len(todo)))
    else:
        print("would move {} files, {:.0f} MB, of {} runs".format(
            sum(map(len, todo.values())), sum(s for fs in todo.values() for _, s in fs) / 1e6, len(todo)))
        for run in todo:
            print("  {} ({})".format(run, len(todo[run])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
