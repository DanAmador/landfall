# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Bring a fixed folder on another computer (for a second Unity editor) to a commit of a project here.

Reuses the relay's SSH invocation (`hub_relay.SSH` and `hub_relay.BOOT`) and its incremental git bundle
(`relay_worker.bundle`) so only commits missing on that computer travel over the network. The owner may work in that
folder too: before it moves, edits and new files go into `<folder>-kept-<date>` beside it and a commit on no branch gets
`refs/sb/kept/<date>`; a folder on another branch than main is left as it is. Files Git ignores (Unity's `Library`) and
those under the project file's `leave` stay. A switched-off device is refused before connecting. A transfer cut off
midway leaves the folder untouched at its previous commit. The folder path is recorded per project under the machine's
`editors` map in `$SB_HUB_HOME/machines.json`.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import sys
import threading
from pathlib import Path
from typing import Any, IO, Callable, Sequence

import hub_devices
import hub_project
import hub_providers
import hub_relay
import relay_worker

EDITOR_DIR = "sb-editor"

# What runs on the other computer over hub_relay.SSH + hub_relay.BOOT: Python 3.8+, standard library only.
REMOTE = r'''
import base64, datetime, filecmp, fnmatch, hashlib, json, os, shlex, shutil, subprocess, sys, time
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

def set_aside(folder, commit, leave, kept, stamp, place):
    """Bring everything the owner made here to safety before the folder moves to `commit`; `kept` says what went where."""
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

    tree = {}
    for line in names(folder, "ls-tree", "-r", "-z", commit):
        about, path = line.split("\t", 1)
        tree[path] = about.split()[2]
    new, left = new_files(folder, leave)
    for path in sorted(in_the_way(folder, tree).union(new)):
        here = folder / path
        if path in tree and is_blob(here, tree[path]):
            continue  # the commit brings the very same file
        old = next((d for d in earlier if same(here, d / "new" / path)), None)
        if old:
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

def guard(folder):
    # The remote process keeps this OS lock even if its SSH client disappears.
    folder.parent.mkdir(parents=True, exist_ok=True)
    f = open(str(folder) + ".sb-editor-lock", "a+b")
    if f.tell() == 0:
        f.write(b"0")
        f.flush()
    f.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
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
    file = (folder / args[0]).resolve()
    if not file.is_file() or folder not in file.parents:
        raise RuntimeError("command must be a file inside the project: " + args[0])
    argv = [str(file), *args[1:]]
    if settings.get("shell") == "git-bash":
        argv = [git_bash(), file.as_posix(), *args[1:]]
    elif settings.get("shell"):
        argv = [settings["shell"], "-c", " ".join(shlex.quote(a) for a in [file.as_posix(), *args[1:]])]
    result = subprocess.run(argv, cwd=str(folder), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    return result.returncode, result.stdout.decode("utf-8", "replace")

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
    verify(folder, commit, settings)
    code, output = command(folder, request["args"], settings, timeout)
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
        if not any(fnmatch.fnmatchcase(path, p) for p in settings.get("stays_here", [])):
            pictures[path] = base64.b64encode(file.read_bytes()).decode("ascii")
    return {"status": "played", "output": output, "exit_code": code, "pictures": pictures}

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
    if settings:
        ready(folder, settings, req["timeout"])
        if req.get("recover"):
            reply(out, {"ok": True})
            return

    busy = why_in_use(folder)
    if busy:
        raise RuntimeError("{} is in use: {}; nothing there was moved".format(folder.as_posix(), busy))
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

    if settings and head == commit:
        result = play(folder, commit, settings, req)
        reply(out, {"ok": True, "folder": folder.as_posix(), "commit": commit, **result})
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
    set_aside(folder, commit, (settings or req).get("leave") or [], KEPT, stamp, place)
    move(folder, commit, req.get("on_main"))
    git(folder, "update-ref", "refs/sb/editor/current", commit)
    result = {}
    if settings:
        if settings.get("after_update"):
            code, output = command(folder, [settings["after_update"]], settings, req["timeout"])
            if code:
                raise RuntimeError("after_update failed: " + output)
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
    sys.stdout.buffer.write(json.dumps({"ok": False, "error": said}).encode("utf-8", "replace") + b"\n")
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


def _exchange(p: subprocess.Popen[bytes], repo_path: str, commit: str, target_folder: str | None, request: dict[str, Any] | None = None, timeout: float = 600) -> dict[str, Any]:
    """Run the handshake + incremental bundle transfer over an already-started remote Python process."""
    assert p.stdin is not None and p.stdout is not None
    script = REMOTE.encode("utf-8")
    on_main = subprocess.run(["git", "-C", repo_path, "merge-base", "--is-ancestor", commit, "refs/heads/main"],
                             capture_output=True, timeout=timeout).returncode == 0
    req = {"folder": target_folder, "commit": commit, "repo_name": _repo_name(repo_path), "on_main": on_main, **(request or {})}
    p.stdin.write(b"%d\n" % len(script) + script + json.dumps(req).encode("utf-8") + b"\n")
    p.stdin.flush()

    hello = _read_json_line(p.stdout)
    if hello.get("ok") is False:
        raise RuntimeError(str(hello.get("error") or "the other computer could not inspect the editor folder"))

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
    it back. RuntimeError when the folder is in use (another branch, an unfinished merge): nothing moved."""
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
    project = hub_project.load_project(repo_path) or {}
    try:
        result = _transport(m, repo_path, sha, target_folder, {"leave": project.get("elsewhere", {}).get("leave") or []})
    except RuntimeError as exc:
        raise RuntimeError(f"editor sync to {name} failed: {exc}") from exc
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
               request: dict[str, Any] | None = None, timeout: float = 600) -> dict[str, Any]:
    cmd = machine.get("command") or [*hub_relay.SSH, machine["host"], hub_relay.BOOT.format(machine.get("python") or "python")]
    with tempfile.TemporaryFile() as errors, subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                               stderr=errors) as p:
        timer = threading.Timer(timeout, p.kill)
        timer.start()
        try:
            if request and request.get("recover"):
                assert p.stdin is not None and p.stdout is not None
                script = REMOTE.encode("utf-8")
                payload = {"folder": folder, "repo_name": _repo_name(repo), "commit": commit, **request}
                p.stdin.write(b"%d\n" % len(script) + script + json.dumps(payload).encode() + b"\n")
                p.stdin.close()
                result = _read_json_line(p.stdout)
            else:
                result = _exchange(p, repo, commit, folder, request, timeout)
            if p.wait(timeout=10) != 0 or result.get("ok") is False:
                raise RuntimeError(str(result.get("error") or "remote process failed"))
            return result
        except (EOFError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"editor connection failed: {exc}") from exc
        finally:
            timer.cancel()
            if p.poll() is None:
                p.kill()
                p.wait()


REMOTE_HOLDER = "sb-hub elsewhere "


def _reservation(home: str | os.PathLike[str], key: str) -> Path:
    directory = Path(home) / "editor-reservations"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / (hashlib.sha256(key.encode()).hexdigest() + ".json")


def run_elsewhere(home: str | os.PathLike[str], name: str, repo: str | os.PathLike[str], commit: str,
                  args: Sequence[str], *, by: str, pictures: Sequence[str] = (), port: int | None = None,
                  timeout: float = 120, idle_timeout: float = 120, sync_timeout: float = 600) -> dict[str, Any]:
    """Run one project-relative command on an exact commit. Pictures are base64 by relative path.

    A played result carries the actual exit code (including failure); all infrastructure failures are not played.
    A durable reservation outlives a dropped connection and is reaped only after a successful idle probe.
    """
    from hub_cli import call
    from hub_http import hub_port_file

    def no(reason: str) -> dict[str, Any]:
        return {"status": "not played", "reason": reason}

    try:
        machine = hub_relay.machines(home).get(name)
        if not machine or machine.get("off"):
            return no(f"{name} is unavailable")
        repo_path, sha = resolve_commit(repo, commit)
        project = hub_project.load_project(repo_path)
        if project is None:
            return no("project has no elsewhere configuration")
        settings = project.get("elsewhere")
        tool_lock = project.get("tool", {}).get("lock")
        if not settings or not settings.get("ready") or not tool_lock or not args:
            return no("project has no complete elsewhere configuration")
        if repo_path not in hub_providers.read_trusted(home):
            return no("project is not trusted")
        if port is None:
            try:
                port = int(hub_port_file(home).read_text().strip())
            except (OSError, ValueError):
                return no("hub is unavailable")
        key = f"{tool_lock}@{name}"
        holder = REMOTE_HOLDER + by + " " + secrets.token_hex(16)
        folder = (machine.get("editors") or {}).get(repo_path)
        marker = _reservation(home, key)
        with open(marker.with_suffix(".lock"), "a+b") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if marker.exists():
                return no("editor has an unfinished reservation")
            payload = {"key": key, "by": holder}
            record = {**payload, "name": name, "repo": repo_path, "commit": sha, "folder": folder,
                      "settings": settings, "armed": False}
            marker.write_text(json.dumps(record), encoding="utf-8")
            code, answer = call(port, "/api/lock", payload, timeout=10)
            if code != 200 or not answer.get("ok"):
                if code == 409 and answer.get("held_by"):  # a definite refusal, not a failed save
                    marker.unlink()
                return no("hub lock unavailable")
            record["armed"] = True
            temp = marker.with_suffix(".tmp")
            temp.write_text(json.dumps(record), encoding="utf-8")
            os.replace(temp, marker)
            machine = hub_relay.machines(home).get(name)
            if not machine or machine.get("off"):
                return no(f"{name} is unavailable")
            request = {"settings": settings, "args": list(args), "pictures": list(pictures),
                       "timeout": timeout, "idle_timeout": idle_timeout}
            result = _transport(machine, repo_path, sha, folder, request,
                                timeout=sync_timeout + 4 * timeout + idle_timeout)
            hub_devices.set_editor(home, name, repo_path, result["folder"])
            code, answer = call(port, "/api/unlock", payload, timeout=10)
            if code != 200 or not answer.get("ok"):
                return no("hub could not release editor lock")
            marker.unlink()
            return result
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return no(str(exc))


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
