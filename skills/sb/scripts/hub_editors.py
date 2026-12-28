# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Bring a fixed folder on another computer (for a second Unity editor) to a commit of a project here.

Reuses the relay's SSH invocation (`hub_relay.SSH` and `hub_relay.BOOT`) and its incremental git bundle
(`relay_worker.bundle`) so only commits missing on that computer travel over the network. Before the first checkout it
sets `core.autocrlf=false` and `core.longpaths=true` on the folder. Untracked files (such as Unity's `Library`) are left alone; changes to tracked files—and any untracked file at a path
the target commit adds—are saved to a patch beside the folder before moving on. A switched-off device is refused before
connecting. A transfer cut off midway leaves the folder untouched at its previous commit. The folder path is recorded
per project under the machine's `editors` map in `$SB_HUB_HOME/machines.json`.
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
import base64, datetime, fnmatch, json, os, shlex, subprocess, sys, time
from pathlib import Path

def git(where, *args):
    r = subprocess.run(["git", "-C", str(where), *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
                       env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    if r.returncode != 0:
        raise RuntimeError("git {} failed: {}".format(args[0], r.stderr.decode("utf-8", "replace").strip()[-400:]))
    return r.stdout.decode("utf-8", "replace").strip()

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

def command(folder, args, settings, timeout):
    file = (folder / args[0]).resolve()
    if not file.is_file() or folder not in file.parents:
        raise RuntimeError("command must be a file inside the project: " + args[0])
    argv = [str(file), *args[1:]]
    if settings.get("shell"):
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
    # Compare content against HEAD, including staged changes. Ignore only CR at EOL.
    if git(folder, "diff", "--no-ext-diff", "--ignore-cr-at-eol", "HEAD", "--"):
        raise RuntimeError("tracked file content differs")
    extra = git(folder, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    if any(p and not any(fnmatch.fnmatchcase(p, pattern) for pattern in settings.get("leave", [])) for p in extra):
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

    exists = (folder / ".git").exists()
    have = []
    has_commit = False
    head = None
    if exists:
        have = git(folder, "for-each-ref", "--format=%(objectname)").split()
        head_r = subprocess.run(["git", "-C", str(folder), "rev-parse", "--verify", "HEAD^{commit}"],
                                stdin=subprocess.DEVNULL, capture_output=True,
                                env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
        if head_r.returncode == 0:
            head = head_r.stdout.decode("utf-8", "replace").strip()
            if head and head not in have:
                have.append(head)
        has_commit = subprocess.run(["git", "-C", str(folder), "cat-file", "-e", commit + "^{commit}"],
                                    stdin=subprocess.DEVNULL, capture_output=True,
                                    env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"}).returncode == 0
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
        for k, v in (("core.autocrlf", "false"), ("core.longpaths", "true")):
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
    if settings and settings.get("before_update"):
        code, output = command(folder, [settings["before_update"]], settings, req["timeout"])
        if code:
            raise RuntimeError("before_update failed: " + output)
    patch_path = None
    head_r = subprocess.run(["git", "-C", str(folder), "rev-parse", "--verify", "HEAD^{commit}"],
                            stdin=subprocess.DEVNULL, capture_output=True,
                            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    if head_r.returncode == 0:
        added_r = subprocess.run(["git", "-C", str(folder), "diff", "--no-renames", "--name-only", "--diff-filter=A",
                                  "-z", "HEAD", commit],
                                 stdin=subprocess.DEVNULL, capture_output=True,
                                 env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
        if added_r.returncode == 0 and added_r.stdout:
            clashes = [p for p in added_r.stdout.decode("utf-8", "surrogateescape").split("\0")
                       if p and ((folder / p).is_file() or (folder / p).is_symlink())]
            for i in range(0, len(clashes), 100):
                git(folder, "add", "-f", "--", *clashes[i:i + 100])
        diff_r = subprocess.run(["git", "-C", str(folder), "diff", "--binary", "HEAD"],
                                stdin=subprocess.DEVNULL, capture_output=True,
                                env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
        if diff_r.returncode != 0:
            raise RuntimeError("git diff failed: {}".format(diff_r.stderr.decode("utf-8", "replace").strip()[-400:]))
        if diff_r.stdout:
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            cand = folder.parent / "{}-{}.patch".format(folder.name, stamp)
            n = 1
            while cand.exists():
                cand = folder.parent / "{}-{}-{}.patch".format(folder.name, stamp, n)
                n += 1
            cand.write_bytes(diff_r.stdout)
            patch_path = cand.as_posix()

    git(folder, "-c", "core.autocrlf=false", "-c", "core.longpaths=true", "checkout", "-q", "--force", "--detach", commit)
    git(folder, "update-ref", "refs/sb/editor/current", commit)
    result = {}
    if settings:
        if settings.get("after_update"):
            code, output = command(folder, [settings["after_update"]], settings, req["timeout"])
            if code:
                raise RuntimeError("after_update failed: " + output)
        ready(folder, settings, req["timeout"])
        result = play(folder, commit, settings, req)
    reply(out, {"ok": True, "folder": folder.as_posix(), "commit": commit, "patch": patch_path, **result})

try:
    main(sys.stdin.buffer, sys.stdout.buffer)
except Exception as e:
    sys.stdout.buffer.write(json.dumps({"ok": False, "error": str(e)}).encode("utf-8", "replace") + b"\n")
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
    req = {"folder": target_folder, "commit": commit, "repo_name": _repo_name(repo_path), **(request or {})}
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
        **{k: done[k] for k in ("status", "output", "exit_code", "pictures") if k in done},
    }


def sync(home: str | os.PathLike[str], name: str, repo: str | os.PathLike[str], commit: str | None = None,
         folder: str | None = None) -> dict[str, Any]:
    """Bring the fixed editor folder for `repo` on machine `name` to `commit` (default: `main`'s newest).
    Records the folder in `$SB_HUB_HOME/machines.json` and returns `{folder, commit, patch, bytes}`."""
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
    try:
        result = _transport(m, repo_path, sha, target_folder)
    except RuntimeError as exc:
        raise RuntimeError(f"editor sync to {name} failed: {exc}") from exc
    hub_devices.set_editor(home, name, repo_path, result["folder"])
    return result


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
