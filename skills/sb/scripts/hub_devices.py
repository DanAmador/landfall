# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The page's Devices list (and `sbhub.py machines`): which computers the hub can use, what each still needs, and which
project runs where. machines.json is the record (hub_relay reads it); what a look at a computer found is kept here, in memory.

A look (`check`) goes over the same SSH connection a run does and asks that computer what a run will need: Python, git,
Claude Code, and which accounts Claude is signed in to there: one in ~/.claude, and one in each ~/.sb-claude/<account>
(`login` gives the line that signs it in). Each is found again among the hub's own, so nobody picks it by hand; the ids
it compares never leave this file, and no sign-in leaves the computer it was made on.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import socket
import subprocess
import threading
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import hub_relay

HOST = re.compile(r"(?:[A-Za-z0-9_][\w.-]*@)?[A-Za-z0-9_](?:[\w.-]*\w)?")  # never an option, never a second word
NAME = re.compile(r"[A-Za-z0-9][\w.-]{0,39}")
LOOK_SECONDS = 45
READY = "Ready."  # all is well there; the page (Devices.tsx) shows any other words
LOOK_AGAIN = 300  # seconds a look holds while the list is open
# what runs there: prints one JSON line. An older Python must read it, so it stays plain
PROBE = r'''
import json, os, shutil, subprocess, sys, threading
for k in list(os.environ):  # a run there gets none of these either (relay_worker.SECRET)
    if k.upper().startswith(("CLAUDE", "ANTHROPIC")):
        del os.environ[k]
def said(*a, **env):
    exe = shutil.which(a[0])
    if not exe:
        return None
    try:
        r = subprocess.run([exe] + list(a[1:]), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
                           env=dict(os.environ, **env))
        return r.stdout.decode("utf-8", "replace").strip()
    except Exception:
        return False
out = {"python": "%d.%d" % sys.version_info[:2], "windows": os.name == "nt", "git": said("git", "--version"), "claude": said("claude", "--version")}
home = os.path.expanduser("~")
def sign_in(s, where, env):
    try:
        with open(os.path.join(where, ".claude.json"), encoding="utf-8") as f:
            a = json.load(f).get("oauthAccount") or {}
        s["account"] = [a.get("accountUuid"), a.get("organizationUuid")]
    except Exception:
        if env:
            return  # nobody signed in with this folder yet
    got = said("claude", "auth", "status", **env)
    try:
        s["signed_in"] = None if got is False else bool(json.loads(got or "{}").get("loggedIn"))
    except Exception:
        pass
try:
    more = sorted(n for n in os.listdir(os.path.join(home, ".sb-claude")) if os.path.isdir(os.path.join(home, ".sb-claude", n)))
except Exception:
    more = []
out["sign_ins"] = [{"folder": n, "signed_in": False, "account": None} for n in [""] + more]
asks = []
for s in out["sign_ins"]:
    where = os.path.join(home, ".sb-claude", s["folder"])
    asks.append(threading.Thread(target=sign_in, args=(s, where, {"CLAUDE_CONFIG_DIR": where}) if s["folder"] else (s, home, {})))
for t in asks:
    t.start()
for t in asks:
    t.join()
sys.stdout.write("\n" + json.dumps(out) + "\n")
'''

_LOOKS: dict[str, dict[str, Any]] = {}  # host -> {at, state, words, fix, where, facts}
_LOOKING: set[str] = set()
_LOCK = threading.Lock()
_WRITING = threading.Lock()  # machines.json is read, changed and written back


# ---- the record ----

def save(home: str | os.PathLike[str], all_: Mapping[str, Mapping[str, Any]]) -> None:
    f = hub_relay.config(home)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name("machines.{}.tmp".format(threading.get_ident()))
    tmp.write_text(json.dumps(all_, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, f)
    hub_relay._READ.pop(str(f), None)  # two writes may fall in one tick of the file's clock


def set_device(home: str | os.PathLike[str], name: str, host: str | None = None, accounts: Iterable[str] | None = None,
               python: str | None = None) -> None:
    """Add a computer, or change one. ValueError when its name or address is no such thing."""
    with _WRITING:
        all_ = {n: dict(e) for n, e in hub_relay.machines(home).items()}
        if not NAME.fullmatch(name) or name == "here":
            raise ValueError("a device's name is letters, digits, dots and dashes, and not `here`")
        if not (host or name in all_):
            raise ValueError("what is its address? For example me@laptop.local")
        if host and not HOST.fullmatch(host):
            raise ValueError("{!r} is no address: write it as user@name.local, or user@192.168.1.20".format(host))
        e = all_.setdefault(name, {"accounts": [], "repos": []})
        e.update({k: v for k, v in (("host", host), ("python", python)) if v})
        if accounts is not None:
            e["accounts"] = [a for a in accounts if a]
            e.pop("folders", None)  # what a look found says nothing of these (hub_relay.account_folder)
        save(home, all_)


def _record(home: str | os.PathLike[str], name: str, host: str, **found: Any) -> None:
    """Keep what a look found on the computer's entry, unless it was changed or taken off the list meanwhile."""
    with _WRITING:
        all_ = {n: dict(e) for n, e in hub_relay.machines(home).items()}
        e = all_.get(name)
        if e and str(e["host"]) == host and any(e.get(k) != v for k, v in found.items()):
            e.update(found)
            save(home, all_)


def add(home: str | os.PathLike[str], host: str) -> str:
    """Add the computer at `host` under the name in its address, and look at it. Its name."""
    host = host.strip()
    if "@" not in host:
        raise ValueError("write it as user@name.local: the user is the one you sign in to that device with")
    if not HOST.fullmatch(host):
        raise ValueError("{!r} is no address: write it as user@name.local, or user@192.168.1.20".format(host[:80]))
    known = hub_relay.machines(home)
    same = next((n for n, e in known.items() if str(e["host"]).lower() == host.lower()), None)
    if same:
        return same
    where = host.rsplit("@", 1)[1]
    first = where if re.fullmatch(r"[\d.]+", where) else where.split(".")[0]
    name, n = first[:36], 2
    while name in known or name == "here":
        name, n = "{}-{}".format(first[:36], n), n + 1
    set_device(home, name, host)
    return name


def remove(home: str | os.PathLike[str], name: str) -> None:
    """Take a computer off the list: its projects run here again. What a run left on it stays there."""
    with _WRITING:
        all_ = {n: dict(e) for n, e in hub_relay.machines(home).items()}
        if all_.pop(name, None) is None:
            raise ValueError("no device named {}".format(name))
        save(home, all_)


def switch(home: str | os.PathLike[str], name: str, on: bool) -> None:
    """Switch a computer off or on again. Off: nothing new starts there and the hub leaves it alone; its projects stay
    its own and run here meanwhile. What runs there now ends first."""
    with _WRITING:
        all_ = {n: dict(e) for n, e in hub_relay.machines(home).items()}
        if name not in all_:
            raise ValueError("no device named {}".format(name))
        all_[name].pop("off", None)
        if not on:
            all_[name]["off"] = True
        save(home, all_)


def give(home: str | os.PathLike[str], repo: str, name: str | None, how: str = "repos") -> str:
    """Run a project's tickets on the computer `name` from now on (None: here); `how` `first`: there when it can take one
    at once, else here (hub_relay.given). It ends what was said before, either way. The project's folder, resolved."""
    path = os.path.realpath(os.path.expanduser(repo))
    if not repo.strip() or not (Path(path) / ".git").exists():
        raise ValueError("{} is no project folder with git in it".format(repo or "that"))
    with _WRITING:
        all_ = {n: dict(e) for n, e in hub_relay.machines(home).items()}
        if name is not None and name not in all_:
            raise ValueError("no device named {}".format(name))
        why = None if name is None else hub_relay.why_not(path)
        if why:
            raise ValueError("{} stays here: {}".format(Path(path).name, why))
        for n, e in all_.items():
            for k in ("repos", "first"):
                e[k] = [r for r, at in zip(e.get(k) or [], hub_relay.given(e, k)) if at != path] + (
                    [path] if n == name and k == how else [])
            if not e["first"]:
                del e["first"]
        save(home, all_)
    return path


def set_editor(home: str | os.PathLike[str], name: str, repo: str, folder: str) -> None:
    """Record the editor folder on `name` for `repo` in machines.json."""
    path = os.path.realpath(os.path.expanduser(repo))
    with _WRITING:
        all_ = {n: dict(e) for n, e in hub_relay.machines(home).items()}
        if name not in all_:
            raise ValueError("no device named {}".format(name))
        editors = dict(all_[name].get("editors") or {})
        editors[path] = folder
        all_[name]["editors"] = editors
        save(home, all_)


def _copies_file(home: str | os.PathLike[str]) -> Path:
    return Path(home) / "editor-copies.json"


def copies(home: str | os.PathLike[str]) -> dict[str, dict[str, dict[str, Any]]]:
    """{device: {repo: how its editor folder there stands}}: `commit`, `at` (since when), `usable` (a command may play
    there), `why` not or why it is behind, `errors` (the compiler's lines for `commit`), `copying` (the commit on its way)
    and `kept` (what the last copy that found work of the owner's set aside). hub_editors writes it."""
    try:
        said = json.loads(_copies_file(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}  # a lost record costs one more copy
    return said if isinstance(said, dict) else {}


def set_copy(home: str | os.PathLike[str], name: str, repo: str, found: Mapping[str, Any] | None, moved: bool = False) -> None:
    """Change what is known of one copy; None forgets it. `moved`: `found` names the commit it is at from now on."""
    f = _copies_file(home)
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f.with_suffix(".lock"), "a") as lease:  # a command line writes it too, not only the hub
        fcntl.flock(lease, fcntl.LOCK_EX)
        all_ = copies(home)
        mine = all_.setdefault(name, {})
        if found is None:
            mine.pop(repo, None)
        else:
            was = mine.get(repo) or {}
            stays = was.get("at") and was.get("commit") == found.get("commit")
            mine[repo] = {**was, **found, **({"at": was["at"] if stays else time.time()} if moved else {})}
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(all_, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, f)


# ---- a look at one computer ----

def key() -> str | None:
    """This computer's public SSH key, as another one is told to let it in; None when it has none."""
    for kind in ("ed25519", "ecdsa", "rsa"):
        try:
            text = (Path.home() / ".ssh" / "id_{}.pub".format(kind)).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if re.fullmatch(r"[\w@.-]+ [A-Za-z0-9+/=]+(?: [^\r\n'\"`$;&|<>]*)?", text):  # it goes into a command to paste
            return " ".join(text.split()[:2])
    return None


def _accounts_of(ids: Any, installed: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The hub's accounts signed in with `ids` [account, organisation]. One account may be here under two names (an old
    folder, hidden or signed out by now): the one the hub can use comes first."""
    if not isinstance(ids, list) or len(ids) != 2 or not ids[0]:
        return []
    found: list[str] = []
    for name, inst in installed.items():
        if (inst.get("kind") or "claude") != "claude":
            continue
        d = Path(str(inst.get("dir") or Path.home() / ".claude")).expanduser()
        for f in (d / ".claude.json", *([Path.home() / ".claude.json"] if d == Path.home() / ".claude" else [])):
            try:
                a = json.loads(f.read_text(encoding="utf-8")).get("oauthAccount") or {}
            except (OSError, ValueError, AttributeError):
                continue
            if [a.get("accountUuid"), a.get("organizationUuid")] == ids:
                found.append(name)
                break
    return sorted(found, key=lambda n: (bool(installed[n].get("hidden")), installed[n].get("login") == "expired"))


def _found(host: str, code: int, out: str, err: str) -> dict[str, Any]:
    """What one look says: {state, words, fix, where} and, when Python answered, {facts}."""
    def no(state: str, words: str, fix: str | None = None, where: str | None = None, **more: Any) -> dict[str, Any]:
        return {"state": state, "words": words, "fix": fix, "where": where, **more}
    facts = None
    for line in out.splitlines():
        try:
            got = json.loads(line)
        except ValueError:
            continue
        facts = got if isinstance(got, dict) and "python" in got else facts
    low = err.lower()
    if facts is None and code == 255:
        if "host key verification failed" in low or "remote host identification has changed" in low:
            return no("setup", "This Mac has not met it yet. Connect once and answer yes, if the fingerprint is that device's.",
                      "ssh " + host, "here")
        if "permission denied" in low:
            return no("setup", "It answers, but does not let this Mac in yet: give it this Mac's key.", None, "key")
        return no("off", "It does not answer. Is it on, awake, on this network, and is its SSH server on?")
    if facts is None:
        return no("setup", "It lets this Mac in, but Python does not run there.", "winget install Python.Python.3.12", "there")
    win = bool(facts.get("windows"))
    more = {"facts": facts}
    if not facts.get("git"):
        return no("setup", "Git is missing there.", "winget install Git.Git" if win else None, "there", **more)
    if facts.get("claude") is None:
        return no("setup", "Claude Code is missing there.", "irm https://claude.ai/install.ps1 | iex" if win else
                  "curl -fsSL https://claude.ai/install.sh | bash", "there", **more)
    if all(s.get("signed_in") is False for s in facts.get("sign_ins") or ()):
        return no("setup", "Claude is signed out there. The desktop app's sign-in is a separate one.", "claude update; claude auth login", "there", **more)
    return no("ready", READY, **more)  # pyright: ignore[reportArgumentType]  # `more` holds the facts about the device, never `fix` or `where`


def _sign_ins(facts: Mapping[str, Any], was: Iterable[str], installed: Mapping[str, Mapping[str, Any]]) -> tuple[
        dict[str, str], list[tuple[str, str]]]:
    """({account: its folder under ~/.sb-claude, "" for ~/.claude}, [(what is wrong with another, the line that mends it)])
    of the sign-ins a look found. A folder signed in to another account than its name says is not used. `was`: the names
    its entry has now, which stay where one account goes by two."""
    was, folders, out, wrong = list(was), {}, [], []
    for s in facts["sign_ins"]:
        folder, names = str(s["folder"]), _accounts_of(s["account"], installed)
        if folder and (folder not in installed or not NAME.fullmatch(folder)):
            continue  # no account of the hub's goes by it
        line = hub_relay.login_line(folder, bool(facts.get("windows")))
        usable = [n for n in names if not installed[n].get("hidden")] or names
        if s["signed_in"] is False:
            if folder or usable:
                out.append((folder or usable[0], "Signed out there: {}.".format(folder or usable[0]), line))
        elif folder and folder not in names:
            wrong.append(("~/.sb-claude/{} there is signed in to {}, so it is not used.".format(
                folder, usable[0] if usable else "an account this hub does not have"), line))
        elif usable:
            name = next((n for n in usable if n in was), folder if folder in usable else usable[0])
            if (s["signed_in"] or name in was) and not set(usable) & set(folders):  # None: it could not tell this time
                folders[name] = folder
    return folders, wrong + [(words, line) for name, words, line in out if name not in folders]


def _ask(m: Mapping[str, Any]) -> dict[str, Any]:
    """What the computer answers now (_found)."""
    host = str(m["host"])
    probe = PROBE.encode()
    cmd = m.get("command") or [*hub_relay.SSH, host, hub_relay.BOOT.format(m.get("python") or "python")]
    try:
        r = subprocess.run(cmd, input=b"%d\n" % len(probe) + probe, capture_output=True, timeout=LOOK_SECONDS)
        return _found(host, r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace"))
    except subprocess.TimeoutExpired:
        return _found(host, 255, "", "")
    except OSError as e:
        return {"state": "off", "words": "ssh does not run here: {}".format(e), "fix": None, "where": None}


def look(home: str | os.PathLike[str], name: str, installed: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Look at one computer now (some seconds); keeps what it found, and the accounts it found on its entry."""
    m = hub_relay.machines(home)[name]
    host, got, folders = str(m["host"]), _ask(m), {}
    if got["state"] == "ready":
        folders, wrong = _sign_ins(got["facts"], m.get("accounts") or (), installed)
        if wrong:
            got.update(words=" ".join(words for words, _ in wrong), fix=wrong[0][1], where="there")
        if not folders:
            got["state"] = "setup"
            if any(s["signed_in"] is None for s in got["facts"]["sign_ins"]):
                got.update(words="Claude there did not say in time who is signed in. Check it again.", fix=None, where=None)
            elif not wrong:
                got.update(words="Claude there is signed in to an account this hub does not have. Sign in with one "
                           "of the hub's, or add that one here.", fix="claude auth login", where="there")
        _record(home, name, host, accounts=list(folders), folders=folders)
    if got.get("facts"):
        _record(home, name, host, windows=bool(got["facts"].get("windows")))
        got["facts"] = {k: got["facts"].get(k) for k in ("claude", "windows")}
    with _LOCK:
        _LOOKS[host] = {**got, "at": time.time()}
    hub_relay.seen(name, host, up=got["state"] != "off", ready=got["state"] == "ready", accounts=list(folders))
    return got


def login(home: str | os.PathLike[str], name: str, account: str, installed: Mapping[str, Mapping[str, Any]]) -> str:
    """The one line to run on the computer `name` to sign in to `account` there. It changes nothing. ValueError when there
    is none."""
    m = hub_relay.machines(home).get(name)
    if m is None:
        raise ValueError("no device named {}".format(name or "that"))
    names = sorted(n for n, e in installed.items() if (e.get("kind") or "claude") == "claude")
    if account not in names or not NAME.fullmatch(account):
        raise ValueError("{} is no Claude account of the hub's: {}".format(account or "that", ", ".join(names) or "it has none"))
    folder, windows = hub_relay.account_folder(m, account), m.get("windows")
    if folder and windows is None:  # no look has said it yet
        windows = None if m.get("off") else (_ask(m).get("facts") or {}).get("windows")
        if windows is None:
            raise ValueError("the hub does not know yet whether {} runs Windows: switch it on, then ask again".format(name))
    return hub_relay.login_line(folder, bool(windows))


def look_soon(home: str | os.PathLike[str], name: str, installed: Mapping[str, Mapping[str, Any]]) -> None:
    """Look on a thread, one at a time for each computer; one switched off is left alone."""
    m = hub_relay.machines(home)[name]
    if m.get("off"):
        return
    host = str(m["host"])
    with _LOCK:
        if host in _LOOKING:
            return
        _LOOKING.add(host)

    def go() -> None:
        try:
            look(home, name, installed)
        except KeyError:
            pass  # taken off the list meanwhile
        finally:
            with _LOCK:
                _LOOKING.discard(host)
    threading.Thread(target=go, daemon=True).start()


# ---- the list ----

def _copy_row(path: str, folder: str, s: Mapping[str, Any]) -> dict[str, Any]:
    return {"path": path, "name": Path(path).name, "folder": folder, "commit": s.get("commit"), "at": s.get("at"),
            "usable": bool(s.get("usable")), "copying": s.get("copying"), "why": s.get("why"),
            "errors": s.get("errors") or [], "kept": s.get("kept") or []}


def named_projects(home: str | os.PathLike[str]) -> set[str]:
    """The project folders the devices themselves name, by a place given to them or an editor folder: `listing` shows
    them beside the hub's own, so the queue reads their number too (Supervisor._set_waits)."""
    return {str(p) for e in hub_relay.machines(home).values()
             for p in (*hub_relay.given(e, "repos"), *hub_relay.given(e, "first"), *(e.get("editors") or {}))}


def listing(home: str | os.PathLike[str], installed: Mapping[str, Mapping[str, Any]], items: Iterable[Mapping[str, Any]],
            repos: Iterable[str], again: bool = True, locks: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """The answer of GET /api/devices. `again`: a look older than LOOK_AGAIN is made anew, for the next answer."""
    all_ = hub_relay.machines(home)
    running: dict[str, int] = {}
    for i in items:
        there = hub_relay.runs_on(i) if i.get("state") == "running" else None
        if there:
            running[there] = running.get(there, 0) + 1
    out, home_of, first = [], {}, set()
    stand = copies(home)
    for name, e in all_.items():
        host = str(e["host"])
        with _LOCK:
            was = _LOOKS.get(host)
        if again and (was is None or time.time() - was["at"] > LOOK_AGAIN):
            look_soon(home, name, installed)
        with _LOCK:
            busy = host in _LOOKING
        why = hub_relay.held(name)
        for r in hub_relay.given(e, "first"):
            home_of[r] = name
            first.add(r)
        for r in hub_relay.given(e, "repos"):  # on both lists by hand: `repos` counts, as in Supervisor._pick
            home_of[r] = name
            first.discard(r)
        d = was or {"state": "new", "words": "Not looked at yet.", "fix": None, "where": None, "at": None}
        if why and d["state"] == "ready":
            d = {**d, "state": "resting", "words": "Its last run failed there, so it rests for up to 10 minutes: " + why}
        elif d["state"] == "ready":  # a run found one of its accounts signed out: the others go on
            rests = [said for n in e.get("accounts") or () if (said := hub_relay.held(name, n))]
            d = {**d, "words": " ".join(([] if d["words"] == READY else [d["words"]]) + rests) or READY}
        out.append({"name": name, "host": host, "on": not e.get("off"), "accounts": list(e.get("accounts") or ()), "state": d["state"], "words": d["words"],
                    "fix": d["fix"], "where": d["where"], "looking": busy, "at": d["at"], "running": running.get(name, 0),
                    "claude": str((d.get("facts") or {}).get("claude") or "").split(" ")[0] or None,
                    **({"copies": [_copy_row(p, f, stand.get(name, {}).get(p) or {}) for p, f in sorted(e["editors"].items())]}
                       if e.get("editors") else {})})
    known = {os.path.realpath(os.path.expanduser(r)) for r in repos if r} | named_projects(home)
    projects = [{"path": p, "name": Path(p).name, "device": home_of.get(p), "first": p in first, "why_not": hub_relay.why_not(p)}
                for p in known if (Path(p) / ".git").exists()]
    from hub_project import load_project, ProjectError
    editors = []
    for repo in sorted(known):
        try:
            project = load_project(repo) or {}
        except ProjectError:
            continue
        lock = project.get("tool", {}).get("lock")
        if not lock:
            continue
        for device in [None, *[d for d in out if repo in (all_[d["name"]].get("editors") or {})]]:
            name = device["name"] if device else None
            holder = ((locks or {}).get(f"{lock}@{name}" if name else lock) or {}).get("by")
            copy = stand.get(name, {}).get(repo, {}) if name else {}
            answering = not device or (device["on"] and device["state"] != "off"
                                      and (device["state"] != "new" or copy.get("usable")))
            editors.append({"project": repo, "device": name, "state": "in use" if holder else "free" if answering else "not answering",
                            "by": holder})
    return {"devices": out, "projects": sorted(projects, key=lambda p: (p["name"].lower(), p["path"])),
            **({"editors": editors} if editors else {}),
            "here": socket.gethostname().split(".")[0], "key": key()}


def change(home: str | os.PathLike[str], what: str, d: Mapping[str, Any], installed: Mapping[str, Mapping[str, Any]]) -> None:
    """One POST /api/devices/<what>. ValueError or KeyError when it cannot be done."""
    if not all(v is None or isinstance(v, str) for k, v in d.items() if k != "on"):
        raise ValueError("every field but `on` is text")
    if what == "add":
        look_soon(home, add(home, d["host"]), installed)
    elif what == "remove":
        remove(home, d["name"])
    elif what == "switch":
        if not isinstance(d["on"], bool):
            raise ValueError("`on` is true or false")
        switch(home, d["name"], d["on"])
        if d["on"]:
            look_soon(home, d["name"], installed)
    elif what == "home":
        give(home, d["repo"], d["name"])
    elif what == "check":
        if d["name"] not in hub_relay.machines(home):
            raise ValueError("no device named {}".format(d["name"]))
        look_soon(home, d["name"], installed)
    else:
        raise ValueError("no such change")
