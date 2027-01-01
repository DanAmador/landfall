# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Bring a fixed folder on another computer (for a second Unity editor) to a commit of a project here.

Reuses the relay's SSH invocation (`hub_relay.SSH` and `hub_relay.BOOT`) and its incremental git bundle
(`relay_worker.bundle`) so only commits missing on that computer travel over the network. The owner may work in that
folder too: before it moves, edits and new files go into `<folder>-kept-<date>` beside it and a commit on no branch gets
`refs/sb/kept/<date>`; a folder on another branch than main is left as it is. Files Git ignores (Unity's `Library`) and
those under the project file's `leave` stay. A switched-off device is refused before connecting. A transfer cut off
midway leaves the folder untouched at its previous commit; an update cut off later leaves `<folder>.sb-editor-unusable`
beside it, and nothing plays there until a later one is through. `Copies` keeps each folder at main's newest finished
commit by itself. `Rehearsal` plays a finished ticket's Play checks there before its turn here. The folder path is recorded per project under the machine's
`editors` map in `$SB_HUB_HOME/machines.json`.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
import tempfile
import sys
import threading
import time
from pathlib import Path
from typing import Any, IO, Callable, Mapping, NamedTuple, Sequence

import hub_devices
import hub_git
import hub_project
import hub_providers
import hub_relay
import relay_worker

EDITOR_DIR = "sb-editor"

# What runs on the other computer over hub_relay.SSH + hub_relay.BOOT: Python 3.8+, standard library only.
REMOTE = r'''
import base64, contextlib, datetime, filecmp, fnmatch, hashlib, json, os, shlex, shutil, subprocess, sys, tempfile, time
from pathlib import Path

def run(where, *args):
    return subprocess.run(["git", "--literal-pathspecs", "-C", str(where), *args], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=600, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})

def raw(where, *args):
    r = run(where, *args)
    if r.returncode != 0:
        raise RuntimeError("git {} failed: {}".format(args[0], r.stderr.decode("utf-8", "replace").strip()[-400:]))
    return r.stdout

def git(where, *args):
    return raw(where, *args).decode("utf-8", "replace").strip()

def names(where, *args):
    return [p for p in raw(where, *args).decode("utf-8", "surrogateescape").split("\0") if p]

def head_of(folder):
    r = run(folder, "rev-parse", "--verify", "HEAD^{commit}")
    return r.stdout.decode().strip() if r.returncode == 0 else None

def branch_of(folder):
    r = run(folder, "symbolic-ref", "-q", "--short", "HEAD")
    return r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else None

def why_in_use(folder):
    """Why this folder must not move at all, or None."""
    if not (folder / ".git").exists():
        if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
            return "it holds files but is no git copy"
        return None
    if not head_of(folder):
        return None
    branch = branch_of(folder)
    if branch not in (None, "main"):
        return "it is on branch " + branch
    for mark in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG"):
        if (folder / git(folder, "rev-parse", "--git-path", mark)).exists():
            return "a merge, rebase or bisect is not finished there"
    if raw(folder, "ls-files", "--unmerged"):
        return "it has unsolved merge conflicts"
    return None

def edits(folder):
    """{path: its patch} for each tracked file that differs from HEAD in more than line endings."""
    found = {}
    for path in names(folder, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", "HEAD", "--"):
        patch = raw(folder, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--binary",
                    "--src-prefix=a/", "--dst-prefix=b/", "--ignore-cr-at-eol", "HEAD", "--", path)
        if patch:
            found[path] = patch
    return found

def new_files(folder, leave):
    """(files Git does not know and does not ignore, those among them that `leave` lets stay)."""
    new, left = [], []
    for path in names(folder, "ls-files", "--others", "--exclude-standard", "-z"):
        (left if any(fnmatch.fnmatchcase(path, pattern) for pattern in leave) else new).append(path.rstrip("/"))
    return new, left

def in_the_way(folder, tree):
    """Untracked files, ignored ones too, that a checkout of `tree` ({path: blob}) would overwrite."""
    fold = (lambda p: p.lower()) if run(folder, "config", "--type=bool", "core.ignorecase").stdout.strip() == b"true" else str
    tracked = {fold(p) for p in names(folder, "ls-files", "-z")}
    found, seen = set(), set()
    for path in tree:
        if fold(path) in tracked:
            continue
        for parent in Path(path).parents:
            parent = parent.as_posix()
            if parent in seen or parent == ".":
                break
            seen.add(parent)
            if ((folder / parent).is_file() or (folder / parent).is_symlink()) and fold(parent) not in tracked:
                found.add(parent)
        here = folder / path
        if here.is_dir() and not here.is_symlink():
            for top, dirs, files in os.walk(str(here)):
                inside = files + [d for d in dirs if os.path.islink(os.path.join(top, d))]
                found.update(p for p in ((Path(top) / f).relative_to(folder).as_posix() for f in inside)
                             if fold(p) not in tracked)
        elif os.path.lexists(str(here)):
            found.add(path)
    return found

def is_blob(file, blob):
    """The file holds what Git holds as `blob`, line endings aside."""
    if file.is_symlink() or not file.is_file():
        return False
    data = file.read_bytes()
    kind = hashlib.sha1 if len(blob) == 40 else hashlib.sha256
    return any(kind(b"blob %d\0" % len(d) + d).hexdigest() == blob for d in (data, data.replace(b"\r\n", b"\n")))

def same(a, b):
    if a.is_symlink() or b.is_symlink():
        return a.is_symlink() and b.is_symlink() and os.readlink(str(a)) == os.readlink(str(b))
    return a.is_file() and b.is_file() and filecmp.cmp(str(a), str(b), shallow=False)

def quoted(text):
    return '"{}"'.format(text) if os.name == "nt" else shlex.quote(str(text))

def kept_place(folder):
    """Choose one dated destination for the update hook and the Git backup."""
    stamp = first = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    prefix = folder.name + "-kept-"
    n = 0
    while (folder.parent / (prefix + stamp)).exists() or run(folder, "rev-parse", "-q", "--verify", "refs/sb/kept/" + stamp).returncode == 0:
        n += 1
        stamp = "{}-{}".format(first, n)
    return stamp, folder.parent / (prefix + stamp)

def tree_of(folder, commit):
    """{path: blob} of a commit."""
    tree = {}
    for line in names(folder, "ls-tree", "-r", "-z", commit):
        about, path = line.split("\t", 1)
        tree[path] = about.split()[2]
    return tree

def set_aside(folder, commit, leave, kept, stamp, place, half):
    """Bring everything the owner made here to safety before the folder moves to `commit`; `kept` says what went where.
    `half`: the tree an earlier move was cut off on the way to; a file it already wrote is no work of the owner's."""
    prefix = folder.name + "-kept-"
    earlier = sorted((d for d in folder.parent.iterdir() if d != place and d.name.startswith(prefix) and d.is_dir()), reverse=True)
    call = "git -C {} ".format(quoted(folder))

    head = head_of(folder)
    if head:
        if not git(folder, "for-each-ref", "--count=1", "--format=%(refname)", "--contains", head):
            ref = "refs/sb/kept/" + stamp
            git(folder, "update-ref", ref, head)
            kept["ref"] = ref
            kept["back"].append(call + "switch -c kept-{} {}".format(stamp, ref))
        patches = [(d, (d / "edits.patch").read_bytes()) for d in earlier if (d / "edits.patch").is_file()]
        fresh = {}
        for path, patch in edits(folder).items():
            if path in half and is_blob(folder / path, half[path]):
                continue
            # A patch names both whole files by hash, so finding it again means the same edit of the same version.
            old = next((d for d, text in patches if patch in text), None)
            if old:
                kept["again"][path] = old.as_posix()
            else:
                fresh[path] = patch
        if fresh:
            place.mkdir(exist_ok=True)
            kept["folder"] = place.as_posix()
            (place / "edits.patch").write_bytes(b"".join(fresh.values()))
            kept["patch"] = (place / "edits.patch").as_posix()
            kept["edits"] = sorted(fresh)
            kept["back"].append(call + "apply --3way --ignore-whitespace {}".format(quoted(kept["patch"])))

    tree = tree_of(folder, commit)
    new, left = new_files(folder, leave)
    for path in sorted(in_the_way(folder, tree).union(new)):
        here = folder / path
        if path in tree and is_blob(here, tree[path]):
            continue  # the commit brings the very same file
        old = next((d for d in earlier if same(here, d / "new" / path)), None)
        if path in half and is_blob(here, half[path]):
            here.unlink()
        elif old:
            here.unlink()
            kept["again"][path] = old.as_posix()
        else:
            there = place / "new" / path
            there.parent.mkdir(parents=True, exist_ok=True)
            if not kept["new"]:
                kept["folder"] = place.as_posix()
                source, target = place / "new", folder
                kept["back"].append("robocopy {} {} /E /XC /XN /XO".format(quoted(source), quoted(target)) if os.name == "nt"
                                    else "rsync -a --ignore-existing {}/ {}/".format(quoted(source), quoted(target)))
            shutil.move(str(here), str(there))
            kept["new"].append(path)
        for parent in here.parents:
            if parent == folder:
                break
            try:
                parent.rmdir()
            except OSError:
                break
    # A file that stays but belongs to one set aside (`a.cs.meta` to `a.cs`) is copied along: its tool may drop it now.
    owners = set(kept["new"]) | {q.as_posix() for p in kept["new"] for q in Path(p).parents}
    for path in left:
        there = place / "new" / path
        if os.path.splitext(path)[0] in owners and (folder / path).is_file() and not there.exists():
            there.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(folder / path), str(there))

def move(folder, commit, on_main):
    """Main goes along only when it is checked out and `commit` is a later one of the project's own main."""
    if on_main and branch_of(folder) == "main" and head_of(folder) and run(
            folder, "merge-base", "--is-ancestor", "HEAD", commit).returncode == 0:
        git(folder, "reset", "-q", "--hard", commit)
    else:
        git(folder, "checkout", "-q", "--force", "--detach", commit)

KEPT = {"folder": None, "patch": None, "edits": [], "new": [], "before_update": [], "again": {}, "ref": None, "back": []}

# Beside the folder from the moment an update starts to change it until its `after_update` is through. While it is
# there nothing plays in the folder: it may hold half of one version, or a version the tool never took in.
# {phase, to, owed, at, errors}. phase: keeping (the owner's work), moving (Git), updating (`after_update`), built (it
# ran and answered 1: the project's own no). owed: an `after_update` must still run before the folder counts.
AT = {"folder": None, "errors": None}

def mark_file(folder):
    return Path(str(folder) + ".sb-editor-unusable")

def mark(folder, phase, to, owed, errors=None):
    new = Path(str(mark_file(folder)) + ".new")
    new.write_text(json.dumps({"phase": phase, "to": to, "owed": owed, "at": time.time(), "errors": errors}), encoding="utf-8")
    os.replace(str(new), str(mark_file(folder)))

def marked(folder):
    try:
        said = json.loads(mark_file(folder).read_text(encoding="utf-8"))
        return said if isinstance(said, dict) else {"owed": True}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"owed": True}

def mend(folder, was):
    """What a move cut off midway can leave in the way of the next one: Git's lock, and files it had taken away."""
    lock = folder / git(folder, "rev-parse", "--git-path", "index.lock")
    # Only a lock made after that move began, and old by now: a git the owner runs is left alone.
    if lock.exists() and was["at"] - 1 <= lock.stat().st_mtime < time.time() - 30:
        lock.unlink()
    git(folder, "checkout-index", "-q", "--all")  # writes only the files that are missing; the scripts below need them

def guard(folder):
    # The remote process keeps this OS lock even if its SSH client disappears.
    folder.parent.mkdir(parents=True, exist_ok=True)
    f = open(str(folder) + ".sb-editor-lock", "a+b")
    if f.tell() == 0:
        f.write(b"0")
        f.flush()
    f.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise RuntimeError("another update or play still runs in " + folder.as_posix())
    return f

def git_bash():
    if os.name != "nt":
        return "bash"
    # Git for Windows ships a non-interactive bash.exe beside its cmd/ and mingw*/ directories.
    # git-bash.exe launches a terminal window and cannot be used for an SSH command.
    git_exe = shutil.which("git")
    if git_exe:
        for parent in Path(git_exe).resolve().parents:
            bash = parent / "bin" / "bash.exe"
            if bash.is_file():
                return str(bash)
    raise RuntimeError("Git for Windows bash.exe not found beside git on PATH")

def command(folder, args, settings, timeout):
    if args[0] in ("python", "python3") and len(args) >= 2 and not args[1].startswith("-"):
        file = (folder / args[1]).resolve()
        if not file.is_file() or folder not in file.parents:
            raise RuntimeError("command must be a file inside the project: " + args[1])
        argv = [sys.executable, str(file), *args[2:]]
    else:
        file = (folder / args[0]).resolve()
        if not file.is_file() or folder not in file.parents:
            raise RuntimeError("command must be a file inside the project: " + args[0])
        argv = [str(file), *args[1:]]
        if settings.get("shell") == "git-bash":
            argv = [git_bash(), file.as_posix(), *args[1:]]
        elif settings.get("shell"):
            argv = [settings["shell"], "-c", " ".join(shlex.quote(a) for a in [file.as_posix(), *args[1:]])]
    with tempfile.TemporaryFile() as said:  # no pipe: a child it leaves behind would hold that open past the limit
        try:
            code = subprocess.run(argv, cwd=str(folder), stdin=subprocess.DEVNULL, stdout=said, stderr=subprocess.STDOUT,
                                  timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            raise RuntimeError("{} took longer than {:g} s and was stopped".format(args[0], timeout))
        said.seek(0)
        return code, said.read().decode("utf-8", "replace")

def ready(folder, settings, timeout):
    code, output = command(folder, [settings["ready"]], settings, timeout)
    if code:
        raise RuntimeError("editor not ready: " + output.strip())

def verify(folder, commit, settings):
    if git(folder, "rev-parse", "HEAD") != commit:
        raise RuntimeError("editor is on another commit")
    if edits(folder):
        raise RuntimeError("tracked file content differs")
    if new_files(folder, settings.get("leave") or [])[0]:
        raise RuntimeError("untracked file content differs")

def reply(out, data):
    out.write(json.dumps(data).encode("utf-8") + b"\n")
    out.flush()

def play(folder, commit, settings, request):
    timeout = request["timeout"]
    if request.get("stage"):
        if git(folder, "rev-parse", "HEAD") != commit:
            raise RuntimeError("editor is on another commit")
    else:
        verify(folder, commit, settings)
    args = list(request["args"])
    picture_folder = request.get("picture_folder")
    scratch = (folder / picture_folder).resolve() if picture_folder else None
    if scratch:
        if folder not in scratch.parents:
            raise RuntimeError("picture folder must be inside the project")
        scratch.mkdir(parents=True)
    try:
        with (tempfile.TemporaryDirectory(prefix="sb-review-") if request.get("probes") else contextlib.nullcontext()) as temporary:
            for index, probe in request.get("probes", {}).items():
                name, content, prefix = probe
                place = Path(temporary) / index
                place.mkdir()
                file = place / Path(name).name
                file.write_bytes(base64.b64decode(content))
                args[int(index)] = prefix + file.as_posix()
            code, output = command(folder, args, settings, timeout)
            deadline = time.monotonic() + request["idle_timeout"]
            while True:
                try:
                    ready(folder, settings, min(timeout, max(0.1, deadline - time.monotonic())))
                    break
                except RuntimeError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(min(1, max(0, deadline - time.monotonic())))
        pictures = {}
        for path in request["pictures"]:
            file = (folder / path).resolve()
            if folder not in file.parents:
                raise RuntimeError("picture must be inside the project")
            # A picture a failed check never took is left out: its answer is what says why, so that still goes back.
            if file.is_file() and not any(fnmatch.fnmatchcase(path, p) for p in settings.get("stays_here", [])):
                pictures[path] = base64.b64encode(file.read_bytes()).decode("ascii")
        return {"status": "played", "output": output, "exit_code": code, "pictures": pictures}
    finally:
        if scratch:
            shutil.rmtree(str(scratch))


def main(stdin, out):
    req_line = stdin.readline()
    if not req_line:
        raise EOFError("the connection closed early")
    req = json.loads(req_line)
    raw_folder = req.get("folder")
    if raw_folder:
        folder = Path(os.path.expanduser(str(raw_folder))).resolve()
    else:
        folder = (Path.home() / "sb-editor" / str(req["repo_name"])).resolve()
    commit = str(req["commit"])
    settings = req.get("settings")
    # All operations on this folder, including manual sync, exclude a detached remote process.
    reservation = guard(folder)
    AT["folder"] = folder
    if req.get("fetch"):
        files = {}
        for path in req["fetch"]:
            file = (folder / path).resolve()
            if folder not in file.parents:
                raise RuntimeError("file must be inside the project: " + path)
            if not file.is_file():
                raise RuntimeError("file not found on remote computer: " + path)
            files[path] = base64.b64encode(file.read_bytes()).decode("ascii")
        reply(out, {"ok": True, "folder": folder.as_posix(), "commit": head_of(folder) or commit, "files": files})
        return
    was = marked(folder)
    if settings and was and not req.get("copy") and not req.get("recover"):
        if was.get("phase") != "built":
            raise RuntimeError("the folder is unusable: an update to {} did not finish; the next copy of main repairs it"
                               .format(str(was.get("to"))[:9]))
        if was.get("to") == commit and not req.get("stage"):
            AT["errors"] = was.get("errors")
            raise RuntimeError("{} failed for this commit: {}".format(settings.get("after_update"), was.get("errors")))
    if settings:
        ready(folder, settings, req["timeout"])
        if req.get("recover"):
            reply(out, {"ok": True})
            return

    busy = why_in_use(folder)
    if busy:
        raise RuntimeError("{} is in use: {}; nothing there was moved".format(folder.as_posix(), busy))
    if was and was.get("phase") == "moving" and head_of(folder):
        if not settings:  # moved by hand: `idle` holds the project's idle check, {} when it has none to ask
            idle = req.get("idle")
            if idle is None:
                raise RuntimeError("the folder is unusable: an update did not finish there, and its repair runs the project's "
                                   "idle check first; trust the project in the hub, then try again")
            if idle:
                ready(folder, idle, req["timeout"])
        mend(folder, was)
    exists = (folder / ".git").exists()
    have = []
    has_commit = False
    head = None
    if exists:
        have = git(folder, "for-each-ref", "--format=%(objectname)").split()
        head = head_of(folder)
        if head and head not in have:
            have.append(head)
        has_commit = run(folder, "cat-file", "-e", commit + "^{commit}").returncode == 0
    out.write(json.dumps({"folder": folder.as_posix(), "have": have, "has_commit": has_commit}).encode() + b"\n")
    out.flush()

    msg_line = stdin.readline()
    if not msg_line:
        raise EOFError("the connection closed early")
    size = int(json.loads(msg_line)["bundle"])
    pack = None
    try:
        if size:
            folder.parent.mkdir(parents=True, exist_ok=True)
            pack = folder.parent / ".sb-editor.{}.{}.bundle".format(folder.name, os.getpid())
            with open(pack, "wb") as f:
                left = size
                while left:
                    part = stdin.read(min(left, 1 << 20))
                    if not part:
                        raise EOFError("the connection closed early")
                    f.write(part)
                    left -= len(part)
        if not exists:
            folder.mkdir(parents=True, exist_ok=True)
            git(folder, "init", "-q")
        # `input` writes files as the project has them and still takes a file with Windows line endings as unchanged.
        for k, v in (("core.autocrlf", "input"), ("core.longpaths", "true")):
            git(folder, "config", k, v)
        if pack is not None:
            git(folder, "-c", "transfer.fsckObjects=true", "fetch", "-q", "--no-tags", "--no-prune",
                str(pack), "+refs/sb/editor/*:refs/sb/editor/*")
    finally:
        if pack is not None and pack.exists():
            pack.unlink()

    if settings and head == commit and not req.get("copy"):
        result = play(folder, commit, settings, req)
        reply(out, {"ok": True, "folder": folder.as_posix(), "commit": commit, **result})
        return
    leave = (settings or req).get("leave") or []
    # `known`: the hub saw this very commit finish here, so with nothing changed since there is nothing to do.
    if req.get("copy") and req.get("known") and head == commit and not was and not edits(folder) and not new_files(folder, leave)[0]:
        reply(out, {"ok": True, "folder": folder.as_posix(), "commit": commit, "patch": None, "kept": None, "status": "copied"})
        return
    stamp, place = kept_place(folder)
    if settings and settings.get("before_update"):
        try:
            code, output = command(folder, [settings["before_update"], place.as_posix()], settings, req["timeout"])
            if code:
                raise RuntimeError("before_update failed: " + output)
        finally:
            if place.exists():
                KEPT["before_update"] = sorted(p.relative_to(place).as_posix() for p in place.rglob("*") if p.is_file())
                if KEPT["before_update"]:
                    KEPT["folder"] = place.as_posix()
                else:
                    shutil.rmtree(str(place))  # made, and nothing to put in it
    owed = bool(settings and settings.get("after_update")) or bool(was and was.get("owed"))
    half = tree_of(folder, was["to"]) if was and was.get("phase") == "moving" else {}
    # A move cut off twice is still a move cut off: its files are told from the owner's until they are dealt with.
    mark(folder, *(("moving", was["to"]) if half else ("keeping", commit)), owed=owed)
    set_aside(folder, commit, leave, KEPT, stamp, place, half)
    mark(folder, "moving", commit, owed)
    move(folder, commit, req.get("on_main"))
    git(folder, "update-ref", "refs/sb/editor/current", commit)
    result = {}
    if settings and settings.get("after_update"):
        mark(folder, "updating", commit, owed)
        code, output = command(folder, [settings["after_update"]], settings, req["timeout"])
        if code == 1:  # it did its work and says no: the version is there, and is broken there
            AT["errors"] = output.strip()[-8000:] or "it said nothing"
            mark(folder, "built", commit, owed, AT["errors"])
        if code:
            if req.get("stage") and req.get("args") and code == 1:
                pass
            else:
                raise RuntimeError("after_update failed: " + output)
    if settings or not owed:
        if not (req.get("stage") and AT["errors"]):
            mark_file(folder).unlink()
    else:
        mark(folder, "updating", commit, owed)  # moved by hand, with no `after_update`: the next copy runs it
    if settings:
        if req.get("copy"):
            result = {"status": "copied"}
        else:
            ready(folder, settings, req["timeout"])
            result = play(folder, commit, settings, req)
    reply(out, {"ok": True, "folder": folder.as_posix(), "commit": commit, "patch": KEPT["patch"],
                "kept": KEPT if KEPT["folder"] or KEPT["again"] or KEPT["ref"] else None, **result})

try:
    main(sys.stdin.buffer, sys.stdout.buffer)
except Exception as e:
    said = str(e)
    if KEPT["folder"] or KEPT["ref"]:  # still say where the saved work is
        said += "; set aside before that: {}. To bring it back: {}".format(
            " and ".join(x for x in (KEPT["folder"], KEPT["ref"]) if x), " ; ".join(KEPT["back"]))
    sys.stdout.buffer.write(json.dumps({
        "ok": False, "error": said, "errors": AT["errors"], "commit": head_of(AT["folder"]) if AT["folder"] else None,
        "unusable": bool(AT["folder"] and marked(AT["folder"]))}).encode("utf-8", "replace") + b"\n")
    sys.stdout.buffer.flush()
    sys.exit(1)
'''


def _repo_name(repo_path: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(repo_path).name).strip("-")
    return cleaned or "repo"


def resolve_commit(repo: str | os.PathLike[str], commit: str | None = None) -> tuple[str, str]:
    """(resolved repo path, full commit SHA). Without `commit`, uses `main`'s newest commit. ValueError when invalid."""
    raw = str(repo).strip()
    if not raw:
        raise ValueError("name the project folder")
    path = os.path.realpath(os.path.expanduser(raw))
    check = subprocess.run(["git", "-C", path, "rev-parse", "--git-dir"], capture_output=True, text=True, timeout=10)
    if check.returncode != 0:
        raise ValueError("{} is no project folder with git in it".format(raw))
    rev = commit.strip() if commit and commit.strip() else "refs/heads/main"
    r = subprocess.run(["git", "-C", path, "rev-parse", "--verify", rev + "^{commit}"], capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        if not (commit and commit.strip()):
            raise ValueError("{} has no `main` branch; pass a commit".format(raw))
        raise ValueError("{!r} is not a commit in {}".format(rev, raw))
    return path, r.stdout.strip()


def _read_json_line(stream: IO[bytes]) -> dict[str, Any]:
    line = stream.readline()
    if not line:
        raise EOFError("the connection to the other computer ended")
    try:
        said = json.loads(line.decode("utf-8", "replace"))
    except ValueError as e:
        raise RuntimeError("unexpected reply from the other computer: {}".format(
            line.decode("utf-8", "replace").strip()[:300])) from e
    if not isinstance(said, dict):
        raise RuntimeError("unexpected reply from the other computer")
    return said


def _exchange(p: subprocess.Popen[bytes], repo_path: str, commit: str, target_folder: str | None, request: dict[str, Any] | None = None,
              timeout: float = 600, seen: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run the handshake + incremental bundle transfer over an already-started remote Python process. `seen` learns what
    a caller needs when this raises: `met` (that computer agreed to begin; before it nothing there is touched) and
    `said`, its own last answer (`unusable`, `errors`, `commit`)."""
    seen = {} if seen is None else seen
    assert p.stdin is not None and p.stdout is not None
    script = REMOTE.encode("utf-8")
    on_main = subprocess.run(["git", "-C", repo_path, "merge-base", "--is-ancestor", commit, "refs/heads/main"],
                             capture_output=True, timeout=timeout).returncode == 0
    req = {"folder": target_folder, "commit": commit, "repo_name": _repo_name(repo_path), "on_main": on_main, **(request or {})}
    first = threading.Timer(30, p.kill) if req.get("review") else None
    if first:
        first.start()
    try:
        p.stdin.write(b"%d\n" % len(script) + script + json.dumps(req).encode("utf-8") + b"\n")
        p.stdin.flush()
        hello = _read_json_line(p.stdout)
    finally:
        if first:
            first.cancel()
    if hello.get("ok") is False:
        seen["said"] = hello
        raise RuntimeError(str(hello.get("error") or "the other computer could not inspect the editor folder"))

    seen["met"] = True
    temp_ref = "refs/sb/editor/tmp-" + secrets.token_hex(8)
    with tempfile.TemporaryDirectory(prefix="sb-editor-") as tmp:
        pack = Path(tmp) / "sync.bundle"
        size = 0
        try:
            if not hello.get("has_commit"):
                # Bound the Git work too, rather than only the SSH process waiting for it.
                bundle = subprocess.run([sys.executable, "-c",
                    "import json,sys; from relay_worker import bundle; print(bundle(*json.loads(sys.argv[1])))",
                    json.dumps([repo_path, {temp_ref: commit}, hello.get("have") or [], str(pack)])],
                    cwd=Path(__file__).parent, capture_output=True, text=True, timeout=timeout, check=True)
                size = int(bundle.stdout.strip())
            p.stdin.write(json.dumps({"bundle": size}).encode("utf-8") + b"\n")
            if size:
                with open(pack, "rb") as f:
                    while part := f.read(1 << 20):
                        p.stdin.write(part)
            p.stdin.flush()
            p.stdin.close()
        finally:
            with contextlib.suppress(RuntimeError):
                relay_worker.git(repo_path, "update-ref", "-d", temp_ref)

    done = _read_json_line(p.stdout)
    if not done.get("ok"):
        seen["said"] = done
        raise RuntimeError(str(done.get("error") or "the other computer could not update the editor folder"))
    return {
        "folder": str(done["folder"]),
        "commit": str(done["commit"]),
        "patch": str(done["patch"]) if done.get("patch") else None,
        "bytes": size,
        "kept": done.get("kept"),
        **{k: done[k] for k in ("status", "output", "exit_code", "pictures") if k in done},
    }


def sync(home: str | os.PathLike[str], name: str, repo: str | os.PathLike[str], commit: str | None = None,
         folder: str | None = None) -> dict[str, Any]:
    """Bring the fixed editor folder for `repo` on machine `name` to `commit` (default: `main`'s newest).
    Records the folder in `$SB_HUB_HOME/machines.json` and returns `{folder, commit, patch, bytes, kept}`. `kept` is None
    or what was set aside: `folder` (dated, beside the copy), `patch` with its `edits`, `new` files, `again` ({path: the
    earlier folder that already holds it}), `ref` of a commit that was on no branch, and `back`, the commands that bring
    it back. RuntimeError when the folder is in use (another branch, an unfinished merge): nothing moved. A folder an
    earlier update left half moved is repaired on the way, once the project's own idle check, if it has one, says yes."""
    if not name:
        raise ValueError("name the device")
    m = hub_relay.machines(home).get(name)
    if not m:
        raise ValueError("no device named {}".format(name))
    if m.get("off"):
        raise ValueError("{} is switched off; turn it on first (sbhub.py machines on {})".format(name, name))
    repo_path, sha = resolve_commit(repo, commit)
    recorded = (m.get("editors") or {}).get(repo_path) if isinstance(m.get("editors"), dict) else None
    target_folder = folder or (str(recorded) if recorded else None)
    elsewhere = (hub_project.load_project(repo_path) or {}).get("elsewhere") or {}
    idle = {} if not elsewhere.get("ready") else elsewhere if repo_path in hub_providers.read_trusted(home) else None
    try:
        result = _transport(m, repo_path, sha, target_folder, {"leave": elsewhere.get("leave") or [], "idle": idle,
                                                               "timeout": Copies.COMMAND})
    except RuntimeError as exc:
        raise RuntimeError(f"editor sync to {name} failed: {exc}") from exc
    finally:
        hub_devices.set_copy(home, name, repo_path, None)  # moved with no `after_update`: the hub's next copy runs it
    hub_devices.set_editor(home, name, repo_path, result["folder"])
    return result


def kept_lines(kept: dict[str, Any] | None) -> list[str]:
    """What an update set aside, where, and the commands that bring it back, one line each."""
    if not kept:
        return []
    lines = []
    if kept["folder"]:
        lines.append("set aside in {}: {}".format(kept["folder"], ", ".join([*kept["edits"], *kept["new"], *kept.get("before_update", [])])))
    if kept["ref"]:
        lines.append("a commit on no branch is kept as {}".format(kept["ref"]))
    lines += ["already kept in {}: {}".format(folder, ", ".join(p for p, f in kept["again"].items() if f == folder))
              for folder in sorted(set(kept["again"].values()))]
    return lines + ["bring it back: " + command for command in kept["back"]]


def _transport(machine: dict[str, Any], repo: str, commit: str, folder: str | None,
               request: dict[str, Any] | None = None, timeout: float = 600, seen: dict[str, Any] | None = None) -> dict[str, Any]:
    cmd = machine.get("command") or [*hub_relay.SSH, machine["host"], hub_relay.BOOT.format(machine.get("python") or "python")]
    with tempfile.TemporaryFile() as errors, subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                               stderr=errors) as p:
        late = threading.Event()
        timer = threading.Timer(timeout, lambda: (late.set(), p.kill()))
        timer.start()
        try:
            if request and (request.get("recover") or request.get("fetch")):
                assert p.stdin is not None and p.stdout is not None
                script = REMOTE.encode("utf-8")
                payload = {"folder": folder, "repo_name": _repo_name(repo), "commit": commit, **request}
                p.stdin.write(b"%d\n" % len(script) + script + json.dumps(payload).encode() + b"\n")
                p.stdin.close()
                result = _read_json_line(p.stdout)
            else:
                result = _exchange(p, repo, commit, folder, request, timeout, seen)
            if p.wait(timeout=10) != 0 or result.get("ok") is False:
                raise RuntimeError(str(result.get("error") or "remote process failed"))
            return result
        except (EOFError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            raise RuntimeError("it took longer than {:g} s and was stopped".format(timeout) if late.is_set()
                               else f"{UNREACHED}: {exc}") from exc
        finally:
            timer.cancel()
            if p.poll() is None:
                p.kill()
                p.wait()


REMOTE_HOLDER = "sb-hub elsewhere "
UNREACHED = "editor connection failed"  # how _transport's error begins when the other computer did not answer


def _reservation(home: str | os.PathLike[str], key: str) -> Path:
    directory = Path(home) / "editor-reservations"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / (hashlib.sha256(key.encode()).hexdigest() + ".json")


class Taken(RuntimeError):
    """The editor there is in use by another turn, or a ticket waits for it: nothing was tried."""


def _take(lease: IO[bytes], line: IO[bytes], marker: Path, record: dict[str, Any], copy: bool,
          lock: Callable[[], Mapping[str, Any]]) -> str | None:
    """Take the turn: the lease, the marker and the hub's lock, or say why not. A copy gives way to a waiting play."""
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return "the editor there is in use"
    why = "editor has an unfinished reservation" if marker.exists() else None
    if copy and not why:
        try:
            fcntl.flock(line, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(line, fcntl.LOCK_UN)
        except BlockingIOError:
            why = "a ticket waits to play there"
    if not why:
        marker.write_text(json.dumps(record), encoding="utf-8")
        answer = lock()
        if answer.get("ok"):
            return None
        if not answer.get("held_by"):  # not a definite refusal but a failed save: the recovery clears the marker
            raise RuntimeError("hub lock unavailable")
        marker.unlink()
        why = "hub lock unavailable"
    fcntl.flock(lease, fcntl.LOCK_UN)
    return why


def _stage_config(home: str | os.PathLike[str], name: str, repo: str | os.PathLike[str]) -> tuple[dict[str, Any], str, dict[str, Any], str]:
    """(machine, real repo path, elsewhere settings, lock key) for a turn or stage on `name`, or RuntimeError."""
    machine = hub_relay.machines(home).get(name)
    if not machine or machine.get("off"):
        raise RuntimeError(f"{name} is unavailable")
    repo_path = os.path.realpath(os.path.expanduser(repo))
    project = hub_project.load_project(repo_path)
    if project is None:
        raise RuntimeError("project has no elsewhere configuration")
    settings = project.get("elsewhere")
    tool_lock = project.get("tool", {}).get("lock")
    if not settings or not settings.get("ready") or not tool_lock:
        raise RuntimeError("project has no complete elsewhere configuration")
    if repo_path not in hub_providers.read_trusted(home):
        raise RuntimeError("project is not trusted")
    return machine, repo_path, settings, f"{tool_lock}@{name}"


def _resolve_port(home: str | os.PathLike[str], hub: Any, port: int | None) -> int | None:
    if hub is not None or port is not None:
        return port
    from hub_http import hub_port_file
    try:
        return int(hub_port_file(home).read_text().strip())
    except (OSError, ValueError):
        raise RuntimeError("hub is unavailable") from None


def _hub_ask(home: str | os.PathLike[str], hub: Any, port: int | None, what: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
    if hub is not None:
        return getattr(hub, what)(payload["key"], payload["by"])
    port = _resolve_port(home, hub, port)
    from hub_cli import call
    code, answer = call(port, "/api/" + what, payload, timeout=10)
    return answer if code in (200, 409) else {"ok": False}


def _turn(home: str | os.PathLike[str], name: str, repo: str | os.PathLike[str], commit: str, request: dict[str, Any], *, by: str,
          seen: dict[str, Any], hub: Any = None, port: int | None = None, wait: float = 0, timeout: float, idle_timeout: float,
          sync_timeout: float, keep_lock: bool = False, raw_by: bool = False) -> dict[str, Any]:
    """One turn in the editor on `name`, a play, a copy (`request["copy"]`), or a whole stage (`keep_lock=True`):
    the lock, the idle check, the device's answer. RuntimeError or ValueError with the reason when it did not happen;
    Taken when it was not this one's turn. `seen["began"]`: the turn was this one's, and what came of it is in
    hub_devices.copies. `hub`: the hub this runs in; without it the lock goes over HTTP."""
    machine, repo_path, settings, key = _stage_config(home, name, repo)
    _, sha = resolve_commit(repo_path, commit)
    holder = by if raw_by else REMOTE_HOLDER + by + " " + secrets.token_hex(16)
    payload = {"key": key, "by": holder}
    port = _resolve_port(home, hub, port)

    def ask(what: str) -> Mapping[str, Any]:
        return _hub_ask(home, hub, port, what, payload)

    marker = _reservation(home, key)
    record = {**payload, "name": name, "repo": repo_path, "commit": sha, "folder": (machine.get("editors") or {}).get(repo_path),
              "settings": settings, "armed": False}
    copy, until = bool(request.get("copy")) and not keep_lock, time.monotonic() + wait
    with open(marker.with_suffix(".lock"), "a+b") as lease, open(marker.with_suffix(".wait"), "a+b") as line:
        if request.get("review"):
            try:
                fcntl.flock(line, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Taken("a ticket waits to play there") from None
        elif not copy:
            fcntl.flock(line, fcntl.LOCK_SH)  # held to the end: a copy that sees it gives way
        while why := _take(lease, line, marker, record, copy, lambda: ask("lock")):
            if time.monotonic() >= until:
                ask("unlock")  # the hub stops counting this one as waiting for the lock
                raise Taken(why)
            time.sleep(0.5)
        if request.get("review"):
            # The lease now protects this play. Let a finished ticket register its wait.
            fcntl.flock(line, fcntl.LOCK_UN)
        record["armed"] = True
        temp = marker.with_suffix(".tmp")
        temp.write_text(json.dumps(record), encoding="utf-8")
        os.replace(temp, marker)
        over = False
        held = False
        kept = []
        seen["began"] = True
        try:
            if copy:
                was = hub_devices.copies(home).get(name, {}).get(repo_path, {})
                request["known"] = was.get("commit") == sha and bool(was.get("usable")) and not was.get("copying")
            hub_devices.set_copy(home, name, repo_path, {"copying": sha})
            machine = hub_relay.machines(home).get(name)
            if not machine or machine.get("off"):
                raise RuntimeError(f"{name} is unavailable")
            result = _transport(machine, repo_path, sha, record["folder"], {
                "settings": settings, "timeout": timeout, "idle_timeout": idle_timeout, **request},
                timeout=sync_timeout + 4 * timeout + idle_timeout, seen=seen)
            over = True
            hub_devices.set_editor(home, name, repo_path, result["folder"])
            kept = kept_lines(result.get("kept"))
            _learned(home, name, repo_path, seen, result["commit"], None)
            if keep_lock:
                held = True
                marker.unlink(missing_ok=True)
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            _learned(home, name, repo_path, seen, sha, str(exc))
            if keep_lock and (seen.get("said") or {}).get("errors"):
                held = True
                marker.unlink(missing_ok=True)
                return {"folder": record["folder"], "commit": sha, "errors": seen["said"]["errors"]}
            if copy and not seen.get("met") and not (seen.get("said") or {}).get("unusable"):
                hub_devices.set_copy(home, name, repo_path, {"why": str(exc)})
            raise
        finally:
            hub_devices.set_copy(home, name, repo_path, {"copying": None, **({"kept": kept} if kept else {})})
            # Nothing began there, or its command ended with a clear no: the turn is over. Any other end may have left
            # something running, so the turn stays taken until recover_elsewhere finds the editor idle.
            if not held and (over or not seen.get("met") or (seen.get("said") or {}).get("errors")):
                if ask("unlock").get("ok"):
                    marker.unlink(missing_ok=True)
                elif over:
                    raise RuntimeError("hub could not release editor lock")
        return result


def _learned(home: str | os.PathLike[str], name: str, repo: str, seen: dict[str, Any], commit: str, why: str | None) -> None:
    """Keep what a turn showed of the copy on `name`: now at `commit` (no `why`), or what is wrong with it."""
    said = seen.get("said") or {}
    if why is None:
        hub_devices.set_copy(home, name, repo, {"commit": commit, "usable": True, "why": None, "errors": None}, moved=True)
    elif said.get("errors"):
        from hub_run import compile_errors  # hub_run reaches this module through hub_state
        lines = compile_errors(said["errors"])[1] or [x.strip() for x in said["errors"].splitlines() if x.strip()][-20:]
        hub_devices.set_copy(home, name, repo, {"commit": said.get("commit"), "usable": False, "errors": lines[:50],
                                                "why": "it does not build there"}, moved=True)
    elif said and (seen.get("met") or said.get("unusable")):
        was = hub_devices.copies(home).get(name, {}).get(repo, {})
        still_usable = not said.get("unusable") and bool(was.get("usable")) and was.get("commit") == said.get("commit")
        hub_devices.set_copy(home, name, repo, {"commit": said.get("commit"), "usable": still_usable,
                                                "why": why, "errors": None}, moved=True)
    elif seen.get("met"):  # no last word from there: it may have stopped anywhere
        hub_devices.set_copy(home, name, repo, {"usable": False, "why": why, "errors": None})


def run_elsewhere(home: str | os.PathLike[str], name: str, repo: str | os.PathLike[str], commit: str,
                  args: Sequence[str], *, by: str, pictures: Sequence[str] = (), port: int | None = None,
                  timeout: float = 120, idle_timeout: float = 120, sync_timeout: float = 600, wait: float = 0, review: bool = False,
                  probes: dict[str, list[str]] | None = None, picture_folder: str | None = None) -> dict[str, Any]:
    """Run one project-relative command on an exact commit. Pictures are base64 by relative path.

    A played result carries the actual exit code (including failure); all infrastructure failures are not played.
    A durable reservation outlives a dropped connection and is reaped only after a successful idle probe.
    `wait`: seconds to wait for the editor there when it is in use; no copy of main starts meanwhile.
    """
    seen: dict[str, Any] = {}
    path = os.path.realpath(os.path.expanduser(repo))
    try:
        if not args:
            raise RuntimeError("no command to run")
        request = {"args": list(args), "pictures": list(pictures), "review": review,
                   "probes": probes or {}, "picture_folder": picture_folder}
        result = _turn(home, name, path, commit, request, by=by, seen=seen, port=port, wait=wait,
                       timeout=timeout, idle_timeout=idle_timeout, sync_timeout=sync_timeout)
        return result
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return {"status": "not played", "reason": str(exc)}


def recover_elsewhere(home: str | os.PathLike[str], unlock: Callable[[str, str], Any]) -> None:
    """Probe abandoned reservations outside the hub state lock, retaining them on any uncertainty."""
    for marker in (Path(home) / "editor-reservations").glob("*.json"):
        try:
            with open(marker.with_suffix(".lock"), "a+b") as lease:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                record = json.loads(marker.read_text(encoding="utf-8"))
                if not record.get("armed"):
                    if unlock(record["key"], record["by"]).get("ok"):
                        marker.unlink()
                    continue
                machine = hub_relay.machines(home).get(record["name"])
                if not machine or machine.get("off") or record["repo"] not in hub_providers.read_trusted(home):
                    continue
                _transport(machine, record["repo"], record["commit"], record["folder"],
                           {"settings": record["settings"], "recover": True, "timeout": 10}, timeout=20)
                if unlock(record["key"], record["by"]).get("ok"):
                    marker.unlink()
        except (OSError, RuntimeError, ValueError, KeyError):
            continue


# ---- a Unity stage held on another computer for its whole run (ticket 416) ----

def stage_devices(home: str | os.PathLike[str], repo: str | os.PathLike[str], *, include_off: bool = False) -> list[str]:
    """Computers with a trusted, configured editor folder for `repo`; normally only those switched on."""
    repo_path = os.path.realpath(os.path.expanduser(repo))
    names = [n for n, m in hub_relay.machines(home).items()
             if (include_off or not m.get("off")) and repo_path in (m.get("editors") or {})]
    if not names:  # asked for every result of every repo: no git start where no computer has a folder for it
        return []
    try:
        project = hub_project.load_project(repo_path) or {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    settings = project.get("elsewhere") or {}
    tool_lock = (project.get("tool") or {}).get("lock")
    if not settings.get("ready") or not tool_lock or repo_path not in hub_providers.read_trusted(home):
        return []
    return names


def _holds_stage(home: str | os.PathLike[str], hub: Any, port: int | None, key: str, by: str) -> bool:
    if hub is not None:
        with hub._lock:
            return (hub._data["locks"].get(key) or {}).get("by") == by
    port = _resolve_port(home, hub, port)
    from hub_cli import call
    code, state = call(port, "/api/state", timeout=10)
    if code != 200 or not isinstance(state, dict):
        return False
    return ((state.get("locks") or {}).get(key) or {}).get("by") == by


def take_stage(home: str | os.PathLike[str], name: str, repo: str | os.PathLike[str], commit: str, *, by: str,
               hub: Any = None, port: int | None = None, timeout: float = 300, idle_timeout: float = 300,
               sync_timeout: float = 600) -> dict[str, Any]:
    """Take `name`'s editor turn for a whole Unity stage and move its copy to `commit` first.
    Keeps `<tool.lock>@<name>` held on success (including when `after_update` exits 1 with compile errors, since the
    integrator fixes those); releases it and raises Taken/RuntimeError on any infrastructure or busy failure."""
    seen: dict[str, Any] = {}
    result = _turn(home, name, repo, commit, {"copy": True}, by=by, seen=seen, hub=hub, port=port,
                   timeout=timeout, idle_timeout=idle_timeout, sync_timeout=sync_timeout,
                   keep_lock=True, raw_by=True)
    if result.get("errors"):
        return {"device": name, "folder": result["folder"], "commit": result["commit"], "errors": result["errors"]}
    return {"device": name, "folder": result["folder"], "commit": result["commit"],
            "kept": kept_lines(result.get("kept"))}


def release_stage(home: str | os.PathLike[str], name: str, repo: str | os.PathLike[str], *, by: str,
                  hub: Any = None, port: int | None = None) -> None:
    """Release a stage's held editor lock on `name`."""
    try:
        _, _, _, key = _stage_config(home, name, repo)
    except RuntimeError:
        repo_path = os.path.realpath(os.path.expanduser(repo))
        try:
            tool_lock = (hub_project.load_project(repo_path) or {}).get("tool", {}).get("lock")
        except (OSError, ValueError, subprocess.SubprocessError):
            tool_lock = None
        if not tool_lock:
            return
        key = f"{tool_lock}@{name}"
    _hub_ask(home, hub, port, "unlock", {"key": key, "by": by})
    marker = _reservation(home, key)
    if marker.exists():
        try:
            if json.loads(marker.read_text(encoding="utf-8")).get("by") == by:
                marker.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


def run_stage_command(home: str | os.PathLike[str], name: str, repo: str | os.PathLike[str], commit: str,
                      args: Sequence[str], *, by: str, hub: Any = None, port: int | None = None,
                      timeout: float = 300, idle_timeout: float = 300, sync_timeout: float = 600,
                      probes: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """Run one project-relative command on `name` under the stage's already-held `<tool.lock>@<name>` turn; `probes`
    travel along (probes_of).
    Syncs `name`'s copy to `commit` if HEAD moved (e.g. after an integrator commit)."""
    seen: dict[str, Any] = {}
    try:
        if not args:
            raise RuntimeError("no command to run")
        machine, repo_path, settings, key = _stage_config(home, name, repo)
        _, sha = resolve_commit(repo_path, commit)
        if not _holds_stage(home, hub, port, key, by):
            raise RuntimeError(f"stage does not hold {key}")
        marker = _reservation(home, key)
        folder = (machine.get("editors") or {}).get(repo_path)
        with open(marker.with_suffix(".lock"), "a+b") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            try:
                result = _transport(machine, repo_path, sha, folder, {
                    "settings": settings, "timeout": timeout, "idle_timeout": idle_timeout,
                    "args": list(args), "pictures": [], "stage": True, "probes": probes or {}},
                    timeout=sync_timeout + 4 * timeout + idle_timeout, seen=seen)
                hub_devices.set_editor(home, name, repo_path, result["folder"])
                _learned(home, name, repo_path, seen, result["commit"], None)
                return result
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                _learned(home, name, repo_path, seen, sha, str(exc))
                raise
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return {"status": "not played", "reason": str(exc)}


def fetch_stage_files(home: str | os.PathLike[str], name: str, repo: str | os.PathLike[str], paths: Sequence[str], *,
                      dest: str | os.PathLike[str] | None = None, by: str, hub: Any = None, port: int | None = None,
                      timeout: float = 120) -> list[str]:
    """Fetch project-relative files from `name`'s editor folder under the stage's held lock."""
    if not paths:
        raise ValueError("name at least one file to fetch")
    machine, repo_path, settings, key = _stage_config(home, name, repo)
    if not _holds_stage(home, hub, port, key, by):
        raise RuntimeError(f"stage does not hold {key}")
    folder = (machine.get("editors") or {}).get(repo_path)
    marker = _reservation(home, key)
    with open(marker.with_suffix(".lock"), "a+b") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX)
        result = _transport(machine, repo_path, "HEAD", folder,
                            {"settings": settings, "timeout": timeout, "fetch": list(paths)}, timeout=timeout + 30)
    files = result.get("files") or {}
    written: list[str] = []
    base = Path(dest) if dest else Path(repo_path)
    for rel in paths:
        if rel not in files:
            raise RuntimeError("missing file in remote reply: " + rel)
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(files[rel]))
        written.append(str(target))
    return written


# ---- a finished ticket's Play checks, before its turn on this computer ----

class Check(NamedTuple):
    """One numbered check of a worker's `## Play checks` that another computer can play and judge."""
    text: str  # the whole check as the worker wrote it
    args: list[str]
    prints: str  # the output holds this when it works
    timeout: float


NEXT_CHECK = re.compile(r"(?:#{3,} +)?(?:\*\*)?\d+[.)]\s")
JUDGES = (0, 1)  # the exits that say something about the work: any other is the tool's own trouble (`tools/play`: 2)
OUTPUT_MAX = 3000  # characters of each output the writer gets back


def split_checks(text: str) -> list[tuple[bool, str]]:
    """`text` in its order as (is a numbered check, its text). What stands between checks and is not part of one (a
    heading, a paragraph of its own) comes as (False, text)."""
    out: list[tuple[bool, list[str]]] = [(False, [])]
    fence, blank = "", True
    for line in text.splitlines():
        mark = re.match(r"\s*(`{3,}|~{3,})(.*)", line)
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = ""
        elif mark:
            fence = mark[1]
        elif NEXT_CHECK.match(line):
            out.append((True, []))
        elif out[-1][0] and (line.startswith("#") or blank and re.match(r"[^\s\-*]|\*\*", line)):
            out.append((False, []))
        out[-1][1].append(line)
        blank = not line.strip()
    return [(numbered, "\n".join(lines).strip()) for numbered, lines in out if "".join(lines).strip()]


# how a field's line begins: a bullet or none, or right behind the check's own number ("1. - **Command**: `...`")
LABEL = r"(?:\A\d+[.)]|^)\s*(?:[-*]\s+)?\*\*"


def _field(check: str, name: str) -> str:
    """What follows `**name**:` on its line, out of its code marks; "" when it is not there."""
    m = re.search(LABEL + r"{}(?::\*\*|\*\*:?)[ \t]*(.+)$".format(name), check, re.M | re.I)
    code = re.fullmatch(r"(`+)(.+?)\1[.;]?", m[1].strip()) if m else None
    if code and code[1] in code[2]:  # two pieces of code on the line: which one is meant cannot be told
        return ""
    return code[2].strip() if code else m[1].strip() if m and "`" not in m[1] and name in PLAIN_FIELDS else ""


PLAIN_FIELDS = ("Minutes", "Covers")  # the fields written as they are, not in code marks
SAME_RUN = re.compile(LABEL + r"Command(?::\*\*|\*\*:?)[ \t]*(?:the )?(?:same (?:run )?|as |run of )+(?:as |of |in )*(?:check )?(\d+)\b"
                      r"(?:'s(?: run)?)?[ \t]*(?:above|\((?:the )?same (?:run|command)\)|,[ \t]*(?:the )?same (?:run|command))?[ \t]*[.;]?[ \t]*$",
                      re.M | re.I)  # and nothing after it: "as check 1, but with a Bat" is another run
BLOCK = re.compile(LABEL + r"Command(?::\*\*|\*\*:?)[ \t]*\n\s*\n?[ \t]*(`{3,}|~{3,})[^\n]*\n(.*?)\n[ \t]*\1", re.M | re.S | re.I)


COVERS = r"(?:in play )?(?:lines? )?\d+(?:\s*(?:-|–|to)\s*\d+)?(?:\s*(?:,\s*and|,|and|&)\s*\d+(?:\s*(?:-|–|to)\s*\d+)?)*\.?"
# what a paragraph beside the numbered checks says when it asks for something more than they do. A compile is no such
# thing ("both probes compiled with `tools/compile-here`"): the hub has compiled before it plays
ASKS_MORE = re.compile(r"`(?:\./)?(?:tools/(?!compile(?:-here)?`)|unity |\.sb/)|```|\bby (?:eye|hand)\b|\balso (?:run|play|look|check)|\bonly (?:if|when|after)\b", re.I)


def asks_more(text: str) -> list[str]:
    """The parts of a `## Play checks` section outside its numbered checks that ask for something: a command, a look by
    eye, an order or a condition. Only an agent can follow those."""
    return [part for numbered, part in split_checks(text) if not numbered and ASKS_MORE.search(part)]


def command_of(check: str) -> str:
    """The one command a check runs: on its **Command** line in code marks, or alone in a code block right under it."""
    block = BLOCK.search(check)
    return _field(check, "Command") or (re.sub(r"\\\n\s*", " ", block[2]).strip() if block else "")


def prints_of(check: str) -> str:
    """The text a check's output holds when it works: its **Prints**, alone in code marks or with words behind it that
    say when it is printed and what a failure prints instead (`OK` when both hold, `OK FAIL` otherwise). A second text
    that names no failure, or a look by eye, leaves open what "works" is: ""."""
    said = _field(check, "Prints")
    line = re.search(LABEL + r"Prints(?::\*\*|\*\*:?)[ \t]*`([^`]+)`(.*)$", check, re.M | re.I)
    if said or not line or "FAIL" in line[1]:
        return said
    others, words = re.findall(r"`([^`]*)`", line[2]), re.sub(r"`[^`]*`", "", line[2])
    joined = not others and re.match(r"\s*,?\s*(?:or|and|then|plus|/|\+)(?:\s|$)", words)
    unclear = joined or re.search(r"\b(?:eye|look|looks|judge[sd]?|pictures?)\b", words, re.I)
    return "" if unclear or any("FAIL" not in o for o in others) else line[1].strip()


def title_of(check: str) -> str:
    return check.splitlines()[0].strip("#* ")


def minutes_of(check: str) -> float:
    minutes = re.match(r"[\d.]*\d", _field(check, "Minutes"))
    return float(minutes[0]) if minutes else 1.0


def covers(check: str) -> set[int]:
    """The In Play lines a check says it judges, by their number in the worker's brief: `1, 3 to 5`. A line that says
    anything more (`1, not 2`, `1 (3 is by eye)`) covers nothing: which numbers it means cannot be told."""
    out: set[int] = set()
    said = _field(check, "Covers")
    if not re.fullmatch(COVERS, said, re.I):
        return out
    for a, b in re.findall(r"(\d+)(?:\s*(?:-|–|to)\s*(\d+))?", said):
        out.update(range(int(a), min(int(b or a), int(a) + 50) + 1))
    return out


def checks_text(report: str | os.PathLike[str]) -> str:
    import hub_unity  # late: hub_unity loads this module
    return hub_unity.play_checks(report)


def inside(path: str, folder: str) -> bool:
    """`path` is a file that is really in `folder`, whatever links or `..` it holds."""
    real, top = os.path.realpath(path), os.path.realpath(folder)
    return bool(folder) and os.path.isfile(real) and real.startswith(top + os.sep)


def plain_args(command: str, folder: str = "") -> list[str] | None:
    """The words of one plain command, or None when only a shell on this computer can run it as it is written: more than
    one command, a variable, a pattern, a redirection, or a path outside the project. A word that is the full path of a
    file in `folder`, the ticket's run folder, may stay: that is where a worker saves a probe it does not commit."""
    quote, skip = "", False
    for c in command:
        if skip:
            skip = False
        elif c == "\\" and quote != "'":
            skip = True
        elif quote:
            if c == quote:
                quote = ""
            elif quote == '"' and c in "$`":
                return None
        elif c in "'\"":
            quote = c
        elif c in "$`;&|<>(){}[]*?~#\n":
            return None
    try:
        args = shlex.split(command)
    except ValueError:
        return None
    for a in args:
        if a.startswith("/") and inside(a, folder) or SHOT.fullmatch(a):
            continue
        value = a.split("=", 1)[1] if re.match(r"--?[\w-]+=", a) else a
        if value.startswith(("/", "~")) or re.match(r"-\w[/~]", a) or ".." in value.split("/") or re.search(r"(?<![\w.])/(?:Users|home|tmp|private|var)/", a):
            return None
    return args or None


def prints_in_output(output: str, args: Sequence[str], expected: str) -> bool:
    """The expected text must come from the command, not the echoed probe, and as a word of its own: PASS-12 is not in
    PASS-12B. A line that starts with FAIL says it did not work, whatever stands beside it. Unity's answers are JSON, so
    a line break in what a probe returned is the two characters `\\n` (sk4te/play-notes#2651: "...\\n2651 OK")."""
    for arg in args:
        if expected in arg:
            output = output.replace(arg, "")
    output = output.replace("\\n", "\n").replace('\\"', '"')
    whole = (r"(?<![\w-])" if expected[0].isalnum() else "") + re.escape(expected) + (r"(?![\w-])" if expected[-1].isalnum() else "")
    return re.search(whole, output) is not None and ("FAIL" in expected or not re.search(r"^\W*FAIL", output, re.M))


def stays_on_mac(check: str, stays_here: Sequence[str]) -> bool:
    for kind in stays_here:
        words = [re.escape(w) for w in kind.split()]
        if words and re.search(r"\b" + r"\s+".join(words).removesuffix("s") + r"s?\b", check, re.I):
            return True
    return False


PLAYER = "tools/play"  # the project's own command that enters Play, runs a probe and always leaves Play again
READS = re.compile(r"[a-z0-9]+(?:_[a-z0-9]+)*_checks?")  # a project's own `unity command` that only looks: `sk4te_rope_check`
WAITS = ("--condition", "--timeout")  # what `job wait` may be given to only wait: its `--on-met` acts, `--async` returns at once


# a picture of the Game view, saved where nothing of the project is: what follows `capture` in a Play session
SHOT = re.compile(r"capture game_view(?: --(?:source (?:camera|game_view|screen)|(?:width|height) \d{2,4}|output-path "
                  r"(?:/tmp|Logs)/[\w.-]+\.(?:png|jpg)))*")


def shots_of(args: Sequence[str]) -> list[str]:
    """The pictures a command's own `capture game_view`s save, as it names them."""
    return [p for a in args if SHOT.fullmatch(a) for p in re.findall(r"--output-path (\S+)", a)]


def pictures_in(check: str, folder: str = "") -> list[str]:
    """Every picture or clip a check names by a path: under /tmp, the project's Logs, or the ticket's run folder."""
    inside_it = re.escape(folder.rstrip("/")) + "/|" if folder else ""
    return list(dict.fromkeys(re.findall(r"(?<![\w/.])((?:" + inside_it + r"/tmp/|Logs/)[\w./-]+\.(?:png|jpe?g|gif|webp|mp4|webm))\b", check)))


def only_looks(command: str) -> bool:
    """Whether a Unity command inside a Play session does nothing but look, take a picture, or wait for a moment in the
    game."""
    if SHOT.fullmatch(command):
        return True
    words = command.split()
    if words[:2] == ["job", "wait"]:
        return all(w in WAITS for w in words[2:] if w.startswith("-"))
    return READS.fullmatch(command.split(" ")[0]) is not None


def only_plays(args: Sequence[str], here: bool) -> bool:
    """Whether a command does nothing but play or look, so it may run with nobody watching: the project's PLAYER (whose
    `--command`s only look or wait too), or, on this computer, a `unity command` that only looks. Anything else may build,
    publish, save or run tests, whatever its check says: an agent decides on that."""
    if list(args[:2]) == ["unity", "command"]:
        return here and len(args) > 2 and READS.fullmatch(args[2]) is not None
    if args[0] != PLAYER or "--ignore-lock" in args:
        return False
    inner = [b for a, b in zip(args, args[1:]) if a == "--command"] + [a.split("=", 1)[1] for a in args if a.startswith("--command=")]
    return all(only_looks(c) for c in inner)


def playable(repo: str, commit: str, check: str, stays_here: Sequence[str], folder: str = "", command: str | None = None,
             here: bool = False) -> Check | None:
    """`check` when it can be played on `commit` with no agent and its output says whether it worked, else None: on the
    other computer, or (`here`) on this one, which also has the project's own `unity command`s. `folder`: the ticket's
    run folder, whose probes travel along. `command`: what it runs when it only names another check's run."""
    if not here and stays_on_mac(check, stays_here):
        return None
    prints, args = prints_of(check), plain_args(command_of(check) if command is None else command, folder)
    if not prints or not args:
        return None
    args[0] = args[0].removeprefix("./")
    if not only_plays(args, here):
        return None
    if args[0] == PLAYER and hub_git._git(repo, "cat-file", "-t", "{}:{}".format(commit, args[0])) != "blob":
        return None
    if not here and (shots_of(args) or folder and any(names_this_mac(a) for a in args if a.startswith("/"))):
        return None
    return Check(check, args, prints, min(1200.0, 180 + 90 * minutes_of(check)))


def names_this_mac(probe: str) -> bool:
    """A probe that itself opens a file by its path on this computer finds nothing on another one."""
    try:
        return re.search(rb"/(?:Users|home|private|var|tmp)/", Path(probe).read_bytes()) is not None
    except OSError:
        return True


def plain_checks(repo: str, commit: str, text: str, stays_here: Sequence[str], folder: str = "",
                 here: bool = False) -> list[tuple[str, Check | None]]:
    """Each numbered check of `text` with how to play it (playable), None for one that needs an agent. A check that says
    it is the run of an earlier one has that one's command: they play once and each reads its own line of the output."""
    commands: dict[int, str] = {}
    out: list[tuple[str, Check | None]] = []
    for numbered, chunk in split_checks(text):
        if not numbered:
            continue
        number = re.search(r"\d+", chunk)
        same = SAME_RUN.search(chunk)
        command = commands.get(int(same[1]), "") if same else command_of(chunk)
        if number:
            commands[int(number[0])] = command
        out.append((chunk, playable(repo, commit, chunk, stays_here, folder, command, here)))
    longest: dict[tuple[str, ...], float] = {}  # one run several checks share has the time of the longest of them
    for _, c in out:
        if c:
            longest[tuple(c.args)] = max(c.timeout, longest.get(tuple(c.args), 0.0))
    return [(chunk, c and c._replace(timeout=longest[tuple(c.args)])) for chunk, c in out]


def probes_of(args: Sequence[str], folder: str | None = None) -> dict[str, list[str]]:
    """The run folder's files among `args`, as run_elsewhere sends them: {position: [name, content, ""]}. `folder`: only
    files really in it, for a command nobody read yet (playable has, where it is not given)."""
    return {str(i): [Path(a).name, base64.b64encode(Path(a).read_bytes()).decode("ascii"), ""]
            for i, a in enumerate(args) if i and a.startswith("/") and (folder is None or inside(a, folder))}


class Rehearsal:
    """A finished ticket's Play checks on another computer's editor, before its turn on this one. What it found is kept in
    `file` in the run folder: a landing that waits for the editor here is judged again later and plays nothing twice.
    The work is known by its commits and by its patch, since a landing rebases it."""

    def __init__(self, home: str | os.PathLike[str], repo: str | os.PathLike[str], file: Path, by: str, port: int | None) -> None:
        self.home, self.repo, self.file, self.by, self.port = home, os.path.realpath(str(repo)), file, by, port
        self.seen: dict[str, Any] = {}
        self.silent: dict[str, str] = {}  # device -> what was said instead of an answer, at the last play
        self.answered: set[str] = set()

    def devices(self) -> list[str]:
        """The computers with an editor for this project that are switched on."""
        return [n for n, m in hub_relay.machines(self.home).items() if not m.get("off") and self.repo in (m.get("editors") or {})]

    def note(self, tree: str | os.PathLike[str], rebased: bool = False) -> None:
        """The work in `tree` as it is now. Before a landing moves it: its last commit and the main it started from,
        unless this same work was noted before. `rebased`: the same work, just moved."""
        head = hub_git._git(tree, "rev-parse", "HEAD")
        if not self.seen:
            with contextlib.suppress(OSError, ValueError):
                self.seen = json.loads(self.file.read_text(encoding="utf-8"))
        if not rebased:
            base = hub_git._git(tree, "merge-base", "HEAD", hub_git._git(self.repo, "rev-parse", "HEAD"))
            patch = self._patch(base, head)
            if not self.seen or head not in self.seen["as"] and (not patch or patch != self.seen["patch"]):
                self.seen = {"commit": head, "base": base, "patch": patch, "as": [], "found": {},
                             **({"sent_back": True} if self.seen.get("sent_back") else {})}
        if head not in self.seen["as"]:
            self.seen["as"].append(head)
            self._save()

    def _patch(self, base: str, head: str) -> str:
        diff = subprocess.run(["git", "-C", self.repo, "diff", "--binary", "--full-index", base, head], capture_output=True)
        got = subprocess.run(["git", "-C", self.repo, "patch-id", "--verbatim"], input=diff.stdout, capture_output=True)
        return got.stdout.decode().split(" ")[0] if diff.returncode == got.returncode == 0 else ""

    def _save(self) -> None:
        temp = self.file.with_suffix(".tmp")
        temp.write_text(json.dumps(self.seen, indent=1), encoding="utf-8")
        os.replace(temp, self.file)

    def met(self, main: str) -> bool:
        """Main has changed, since the ticket started, a file the ticket changes too: what was played is not what lands."""
        def files(to: str) -> set[str]:
            code, out, _ = hub_git._git_run(self.repo, "diff", "--name-only", "--no-renames", "-z", self.seen["base"], to)
            if code:
                raise RuntimeError("cannot tell what changed since " + self.seen["base"][:9])
            return set(filter(None, out.split("\0")))
        return bool(files(self.seen["commit"]) & files(main))

    def passed(self, text: str) -> list[dict[str, Any]]:
        """What passed there of the checks in `text`, each {check, device, args, output, secs}."""
        found = self.seen.get("found") or {}
        return [{"check": c, **found[c]} for numbered, c in split_checks(text) if numbered and (found.get(c) or {}).get("passed")]

    def left(self, text: str) -> list[Check]:
        """The checks in `text` another computer can judge and has not judged yet."""
        stays = (hub_project.load_project(self.repo) or {}).get("elsewhere", {}).get("stays_here") or []
        return [p for c, p in plain_checks(self.repo, self.seen["commit"], text, stays, str(self.file.parent))
                if p and c not in self.seen["found"]]

    def play(self, checks: Sequence[Check], devices: Sequence[str], going: Callable[[], object] = lambda: None,
             writer: bool = False) -> list[dict[str, Any]]:
        """Play `checks` on the ticket's last commit, on the first of `devices` that takes them; one that fails is played
        again there on the main the ticket started from. Returns those that pass on that main, each {check, device,
        args, ticket, main, secs}: the ticket broke them. One that fails there too is a check of something new, and
        mostly its own script is wrong, since nobody has run it before: with `writer` it is returned as well, once in
        the ticket's life, while mending it costs no turn here. Otherwise it is kept as this computer's to play; one
        that did not play is not kept. `going` is called before each play and may raise."""
        failed: list[tuple[Check, dict[str, Any]]] = []
        ran: dict[tuple[str, str], dict[str, Any]] = {}  # (commit, command) -> its answer: checks may share one run
        device = ""

        def one(name: str, commit: str, check: Check, again: bool) -> dict[str, Any]:
            key = (commit, json.dumps(check.args))
            if key in ran:
                return self._judged(ran[key], check)
            got = self._one(name, commit, check, again=again)
            if got["status"] == "played":
                ran[key] = got
            return got
        for check in checks:
            for name in [device] if device else devices:
                going()
                got = one(name, self.seen["commit"], check, again=bool(device))
                if got["status"] == "played":
                    device = name
                    self.answered.add(name)
                    self.silent.pop(name, None)
                    break
                if str(got.get("reason") or "").startswith(UNREACHED):
                    self.silent[name] = str(got["reason"])
            else:
                break  # off, busy or silent: the rest is this computer's
            if got["works"]:
                self.seen["found"][check.text] = {"passed": True, "device": device, "args": check.args,
                                                  "output": got["output"][-OUTPUT_MAX:], "secs": got["secs"]}
                self._save()
            elif got["exit_code"] in JUDGES:
                failed.append((check, got))
        broke: list[dict[str, Any]] = []
        for check, got in failed:
            going()
            main = one(device, self.seen["base"], check, again=True)
            if main["status"] != "played":
                break
            if main["works"] or writer and not self.seen.get("sent_back"):
                broke.append({"check": check.text, "device": device, "args": check.args, "ticket": got, "main": main, "secs": got["secs"]})
            else:
                self.seen["found"][check.text] = {"passed": False, "device": device}
                self._save()
        if any(not b["main"]["works"] for b in broke):
            self.seen["sent_back"] = True
            self._save()
        return broke

    def _one(self, name: str, commit: str, check: Check, again: bool) -> dict[str, Any]:
        """One check on `commit` on `name`: run_elsewhere's answer, with `works` and `secs`. `again`: this ticket played
        there just now, so a copy of main that began in between is waited for, and files the play itself changed are
        set aside once."""
        began = time.monotonic()

        def run() -> dict[str, Any]:
            return run_elsewhere(self.home, name, self.repo, commit, check.args, by=self.by, port=self.port,
                                 timeout=check.timeout, wait=60 if again else 0, probes=probes_of(check.args))
        got = run()
        if again and got["status"] != "played" and "content differs" in got["reason"]:
            try:
                from hub_cli import call
                sync(self.home, name, self.repo, commit)
                # that refusal kept its turn there until the editor is seen idle: see to it now, not at the hub's next look
                recover_elsewhere(self.home, lambda key, by: call(self.port, "/api/unlock", {"key": key, "by": by}, timeout=10)[1])
                got = run()
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                got = {"status": "not played", "reason": str(exc)}
        return self._judged({**got, "secs": round(time.monotonic() - began, 1)}, check)

    @staticmethod
    def _judged(got: dict[str, Any], check: Check) -> dict[str, Any]:
        return {**got, "works": got["status"] == "played" and got["exit_code"] == 0
                and prints_in_output(got.get("output") or "", check.args, check.prints)}


def broke_text(broke: Sequence[Mapping[str, Any]], commit: str, base: str) -> str:
    """What the writer gets back: each check with its output on the ticket's commit and on main."""
    title = lambda b: title_of(b["check"])
    worked, new = [b for b in broke if b["main"]["works"]], [b for b in broke if not b["main"]["works"]]
    lines = ["; ".join("{}, played on {}: {}".format(what, broke[0]["device"], "; ".join(title(b) for b in those)) for what, those in (
        ("a Play check that works on main fails with this work", worked), ("a Play check of yours fails", new)) if those),
        "Nothing landed and nothing was played on this computer. Keep each check's numbers as they are unless the ticket changes them."]
    if new:
        lines += ["A check that fails on main too is new, and its script has never run before, so read what it printed first: "
                  "mostly the script is wrong (its player has no gamepad, it starts before the thing it looks for is there, it "
                  "stands in a wall). Mend the script or the work, whichever is wrong, and keep what the check proves."]
    for b in broke:
        lines += ["", b["check"]]
        for what, sha, got in (("your commit", commit, b["ticket"]), ("main", base, b["main"])):
            lines += ["", "On {} ({}): exit {}, output:".format(what, sha[:9], got["exit_code"]), "~~~~",
                      got["output"][-OUTPUT_MAX:].rstrip() or "(nothing)", "~~~~"]
    return "\n".join(lines)


# ---- the copies follow main ----

def finished(hub: Any, repo: str) -> str | None:
    """The newest commit of `repo`'s main that no landing can still take back: main's own, or what was there before the
    oldest landing still under way (or one whose back-out failed). None while that cannot be told: ask again."""
    head = hub_git._git(repo, "rev-parse", "--verify", "refs/heads/main^{commit}")
    here = lambda r: bool(r) and os.path.realpath(str(r)) == repo
    with hub._lock:
        queue = hub._data["queue"]
        under_way = [dict(r) for r in [*(held.get("landing") or {} for held in hub._data["locks"].values()),
                                       *(queue.get("checking") or {}).values(), *(queue.get("undo_failed") or {}).values()]
                     if here(r.get("repo"))]
        told = {r.get("key") for r in under_way}
        # its row says `landing` before main moves, and until its result is written
        if any(i.get("state") == "landing" and here(i.get("repo")) and i["key"] not in told for i in queue["items"]):
            return None
    if not head or hub_git._git(repo, "rev-parse", "--verify", "refs/heads/main^{commit}") != head:
        return None  # main moved while this looked
    for before in (r.get("before") for r in under_way):
        if not before:
            return None
        if hub_git._git_run(repo, "merge-base", "--is-ancestor", before, head)[0] == 0:
            head = before
        elif hub_git._git_run(repo, "merge-base", "--is-ancestor", head, before)[0] != 0:
            return None
    return head


class Copies:
    """Keeps each other computer's copy at main's newest finished commit: `watch` is a step of the hub's tick and starts
    at most one copy a computer, on a thread. It compares the copy with main, so a landing, a computer switched on, a
    play that moved the copy and a hub restart all lead here. What it did is in hub_devices.copies."""
    QUIET = 30.0  # seconds nothing changes before a copy starts: landings close together make one
    AGAIN = 60.0  # seconds until the next try; each copy that began and failed doubles it, up to
    AGAIN_MAX = 1800.0
    TAKEN = 5.0  # after a turn someone else had
    COMMAND, SEND = 300.0, 600.0  # the time limit of each of the project's commands there, and of the transfer

    def __init__(self, hub: Any) -> None:
        self.hub = hub
        self.threads: dict[str, threading.Thread] = {}  # device -> its copy
        self.off: set[str] = set()
        self.look: set[tuple[str, str]] = set()  # switched on again: ask there, whatever the record says
        self.since: dict[tuple[str, str], tuple[tuple[str, Any], float]] = {}  # (device, repo) -> (what is compared, since when)
        self.next: dict[tuple[str, str], tuple[str, float, int]] = {}  # (device, repo) -> (commit, not before, failed tries)

    def watch(self) -> None:
        home, now = self.hub.home, self.hub.now()
        for name, m in hub_relay.machines(home).items():
            repos = list(m.get("editors") or {})
            if m.get("off"):
                self.off.add(name)
                continue
            if name in self.off:
                self.off.discard(name)
                self.look.update((name, r) for r in repos)
                for r in repos:
                    self.next.pop((name, r), None)
            for repo in repos:
                if name in self.threads and self.threads[name].is_alive():
                    break
                commit = finished(self.hub, repo)
                if commit and self._due(name, repo, commit, now):
                    self.threads[name] = threading.Thread(target=self._copy, args=(name, repo, commit), daemon=True)
                    self.threads[name].start()

    def _due(self, name: str, repo: str, commit: str, now: float) -> bool:
        at, was = (name, repo), hub_devices.copies(self.hub.home).get(name, {}).get(repo, {})
        compared = (commit, was.get("commit"))
        if self.since.get(at, (None, 0))[0] != compared:
            self.since[at] = (compared, now)
        # `copying` with no thread: an earlier hub ended in the middle. A version that does not build is not built again.
        if at not in self.look and not was.get("copying") and (was.get("usable") or was.get("errors")) and (
                was.get("commit") == commit or was.get("commit") and self._same(repo, was["commit"], commit)):
            return False
        tried, not_before, _ = self.next.get(at, ("", 0.0, 0))
        return now - self.since[at][1] >= self.QUIET and (tried != commit or now >= not_before)

    @staticmethod
    def _same(repo: str, a: str, b: str) -> bool:
        """The same files: a landing that was taken back leaves main as it was, and nothing to send."""
        tree = hub_git._git(repo, "rev-parse", "--verify", a + "^{tree}")
        return bool(tree) and tree == hub_git._git(repo, "rev-parse", "--verify", b + "^{tree}")

    def _copy(self, name: str, repo: str, commit: str) -> None:
        home, at, seen = self.hub.home, (name, repo), {}
        wait, tries = self.AGAIN, self.next.get(at, ("", 0.0, 0))
        failed = tries[2] if tries[0] == commit else 0
        try:
            _turn(home, name, repo, commit, {"copy": True}, by="copy of main", seen=seen, hub=self.hub,
                  timeout=self.COMMAND, idle_timeout=self.COMMAND, sync_timeout=self.SEND)
            wait, failed = 0, 0
            self.look.discard(at)
        except Taken:
            wait = self.TAKEN
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            if not seen.get("began"):  # the project's settings, its trust or the hub's lock: no turn kept the reason
                hub_devices.set_copy(home, name, repo, {"why": str(exc)})
            if (seen.get("said") or {}).get("errors"):
                self.look.discard(at)
            elif seen.get("met"):
                failed += 1
                wait = min(self.AGAIN * 2 ** (failed - 1), self.AGAIN_MAX)
        finally:
            self.next[at] = (commit, self.hub.now() + wait, failed)
