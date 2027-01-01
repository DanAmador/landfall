# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Taking a landing back out: the Unity stage's verdict, reverts by name, putting the work back and the undo hold."""
from __future__ import annotations

import functools
import re
import sys
import threading
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, TypeVar

import sbqueue

if TYPE_CHECKING:
    from hub_state import Hub

_Item = TypeVar("_Item", bound=Mapping[str, Any])


def dirty_files(repo: str | Path, among: Iterable[str] | None = None) -> list[str]:
    """The tracked files with unsaved changes in the checkout. `among`: only these files, untracked ones too, since
    git refuses to land over either."""
    only = sorted(among or ())
    if among is not None and not only:
        return []
    rc, out, _ = hub_git._git_run(repo, *(("--literal-pathspecs", "status", "--porcelain", "--untracked-files=all", "--", *only)
                                          if only else ("status", "--porcelain", "--untracked-files=no")),
                                  timeout=60, strip=False)
    return sorted({l[3:].split(" -> ")[-1].strip('"') for l in out.splitlines() if len(l) > 3}) if rc == 0 else []


def tidy_stage(repo: str | Path, stage: Mapping[str, Any], patch: str | Path) -> list[str]:
    """The files the stage itself changed (its landing's and its integrator's commits') that the Unity stage left with
    unsaved changes and that were clean when it began: their changes saved to `patch`, then the files restored, so a
    back-out or the next landing meets them clean. Any other file is left as it is. The files restored."""
    keys: str | list[str] = [m["key"] for m in stage["members"]] if stage.get("members") else stage["key"]
    mine = set(hub_git._git(repo, "diff", "--name-only", stage["before"], stage["sha"]).splitlines()) | {
        f for c in stage_commits(repo, stage["sha"], keys)
        for f in hub_git._git(repo, "show", "--name-only", "--format=", c).splitlines()}
    left = [f for f in dirty_files(repo) if f in mine and f not in set(stage.get("dirty") or ())]
    if left:
        rc, out, _ = hub_git._git_run(repo, "diff", "--", *left, timeout=60)
        try:
            Path(patch).write_text(out if rc == 0 else "", encoding="utf-8")
        except OSError:
            return []  # nothing restored when its changes could not be kept
        with hub_kinds.of(repo).closed_for_git(repo):
            hub_git._git_run(repo, "checkout", "--", *left, timeout=60)
    return left


def stage_verdict(report: str | Path) -> str | None:
    """The integrator's last `VERDICT:` line (works, broken, no unity), or None when it wrote none."""
    try:
        text = Path(report).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    found = re.findall(r"^\s*VERDICT:\s*(works|broken|no unity)\s*$", text, re.M | re.I)
    return found[-1].lower() if found else None


def stage_commits(repo: str | Path, sha: str, key: str | Iterable[str]) -> list[str]:
    """The commits after the landing `sha` whose Ticket line names `key` (one map#num key or several, for a bundle):
    its Unity stage's own fixes, newest first. Whatever anyone else committed meanwhile is not among them."""
    want = {key} if isinstance(key, str) else set(key)
    own: list[str] = []
    for row in hub_git._git(repo, "log", "--format=%H\x1f%B\x1e", "{}..HEAD".format(sha)).split("\x1e"):
        h, _, body = row.partition("\x1f")
        m = re.fullmatch(r"(.+)/0*(\d+)", (re.findall(r"^Ticket: *(\S+) *$", body, re.M) or [""])[-1])
        if h.strip() and m and "{}#{}".format(m.group(1), int(m.group(2))) in want:
            own.append(h.strip())
    return own

def revert_landing(repo: str | Path, before: str, sha: str, why: str,
                   own: Iterable[str] = ()) -> tuple[str | None, str | None]:
    """Undo one landing, the commits before..sha, and `own`, the commits its Unity stage made after it (newest first),
    by one new commit on the checkout's branch that names each of them on an `Undoes:` line. Only those: whatever
    else came after the landing is kept. History is never rewritten. (None, the revert's sha), or (why not, None).
    Nothing to undo when sha is not on the branch or a revert of it is already there."""
    own = list(own)
    head = hub_git._git(repo, "rev-parse", "HEAD")
    if not head or (before == sha and not own) or hub_git._git_run(repo, "merge-base", "--is-ancestor", sha, head)[0] != 0:
        return None, None
    mark = "Undoes-landing: {}..{}".format(before, sha)
    if _revert_of(repo, before, sha):
        return None, None
    why_not, tree = _without(repo, head, [(c + "^", c) for c in own] + ([(before, sha)] if before != sha else []))
    if why_not:
        return why_not, None
    undone = own + (hub_git._git(repo, "rev-list", "{}..{}".format(before, sha)).split() if before != sha else [])
    touched = set(hub_git._git(repo, "diff", "--name-only", "-z", head, tree).split("\0")) - {""}
    hit = [f for f in dirty_files(repo) if f in touched]
    patch = _undo_patch(repo, sha)
    msg = "revert: back out {}\n\n{}\n\n{}\n{}\n{}".format(
        hub_git._git(repo, "log", "-1", "--format=%s", sha), why, mark, "\n".join("Undoes: " + c for c in undone),
        "".join("{}{}\n".format(hub_git.DROPPED, f) for f in hit) + ("Dropped-kept-in: {}\n".format(patch) if hit else ""))
    rc, new, err = hub_git._git_run(repo, "commit-tree", tree, "-p", head, "-m", msg)
    if rc != 0:
        return "git commit-tree failed: " + hub_base.firstline(err), None
    hub_git.checkout_lock(repo)  # a crashed git's leftover lock goes first; a live one is waited for (UNDO_LOCK_WAIT)
    with hub_kinds.of(repo).closed_for_git(repo):
        for _ in range(2):  # Unity may write one of them again between the drop and the merge: once more then
            dropped = _drop_for_revert(repo, touched, patch)
            if dropped:
                print("sb hub: the back-out of {} dropped the main folder's own changes to {} (the revert changes "
                      "them); they are kept in {}".format(sha[:9], ", ".join(dropped), patch), file=sys.stderr,
                      flush=True)
            rc, out, err = hub_git._git_run(repo, "merge", "--ff-only", "--quiet", new.strip(), timeout=300,
                                    lock_wait=hub_git.UNDO_LOCK_WAIT)
            if rc == 0 or "would be overwritten" not in (err or out):
                break
    if rc != 0:
        return "git merge --ff-only of the revert failed: " + hub_base.firstline(err or out), None
    return None, new.strip()


def _without(repo: str | Path, head: str, steps: Sequence[tuple[str, str]]) -> tuple[str | None, str]:
    """(None, the files of `head` with each step's changes, base..tip, taken out, newest step first), or (why not, "").
    Nothing in the checkout changes."""
    top, tree = head, ""
    for n, (base, tip) in enumerate(steps):  # each undone on top of the last; a step is a commit only in between
        rc, out, err = hub_git._git_run(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages",
                                        "--merge-base", tip, top, base)
        if rc != 0:
            later = out.splitlines()[1:] if rc == 1 else []
            return "later work changed the same lines as {} in {}".format(tip[:9], ", ".join(later)) if later else \
                "git merge-tree could not undo {}: {}".format(tip[:9], hub_base.firstline(err or out)), ""
        tree = out.split()[0]
        if n < len(steps) - 1:
            rc, top, err = hub_git._git_run(repo, "commit-tree", tree, "-p", top, "-m", "sb hub: a step of a back-out")
            if rc != 0:
                return "git commit-tree failed: " + hub_base.firstline(err), ""
            top = top.strip()
    return None, tree


# ---- a whole ticket taken out by hand: `sbhub.py back-out`, the command the hand-review list gives ----
# The list used to name the commits of the ticket's last run: work that landed on an earlier try stayed on main and
# nothing said so, and a merge among them stopped git halfway (final review of 2026-12-31).

GIT_REVERT = re.compile(r"^This reverts commit ([0-9a-f]{40})(?:, reversing\s+changes made to ([0-9a-f]{40}))?", re.M)


@functools.lru_cache(maxsize=16)
def _on_branch(repo: str, head: str) -> tuple[dict[str, list[str]], frozenset[str]]:
    """({map#num: its commits that `head` still has in effect, newest first}, every commit some revert took out). A
    merge that settled a ticket's conflict is that ticket's. A revert that was itself reverted took nothing out."""
    live: dict[str, list[str]] = {}
    gone: set[str] = set()
    for row in hub_git._git(repo, "log", "--topo-order", "--format=%H\x1f%B\x1e", "-E",
                            "--grep=^(Ticket|Conflict-of|Undoes): ", "--grep=^This reverts commit ", head).split("\x1e"):
        sha, _, body = row.strip().partition("\x1f")
        if not sha or sha in gone:
            continue
        gone.update(re.findall(r"^Undoes: ([0-9a-f]{40})$", body, re.M))
        for c, side in GIT_REVERT.findall(body):
            gone.update([c, *(hub_git._git(repo, "rev-list", "{}..{}".format(side, c)).split() if side else ())])
        m = re.fullmatch(r"(.+)/0*(\d+)", (re.findall(r"^(?:Ticket|Conflict-of): *(\S+) *$", body, re.M) or [""])[-1])
        if m:
            live.setdefault("{}#{}".format(m[1], int(m[2])), []).append(sha)
    return live, frozenset(gone)


def ticket_work(repo: str | Path, key: str, sha: str | None = None) -> list[str]:
    """The commits of ticket `key` (map#num) the checkout's branch still has in effect, newest first, whichever try
    landed them. `sha`: the one to take when none carries its `Ticket:` line, unless it is some other ticket's."""
    head = hub_git._git(repo, "rev-parse", "HEAD")
    if not head:
        return []
    live, gone = _on_branch(str(repo), head)
    if live.get(key):
        return list(live[key])
    full = hub_git._git(repo, "rev-parse", "-q", "--verify", sha + "^{commit}") if sha else ""
    other = any(full in theirs for theirs in live.values())
    there = full and full not in gone and not other and hub_git._git_run(repo, "merge-base", "--is-ancestor", full, head)[0] == 0
    return [full] if there else []


def _steps_of(repo: str | Path, commits: Sequence[str]) -> tuple[str | None, list[tuple[str, str]]]:
    """(None, how to undo `commits`, newest first, as _without takes them), or (why not, []). A merge goes with all it
    brought in from the ticket's side, whichever parent that is; one that brought in anyone else's work is refused."""
    mine, covered = set(commits), set[str]()
    steps: list[tuple[str, str]] = []
    for c in commits:
        if c in covered:
            continue
        parents = hub_git._git(repo, "log", "-1", "--format=%P", c).split()
        if not parents:
            return "{} is the project's first commit".format(c[:9]), []
        base = c + "^"
        if len(parents) > 1:
            for p in parents:
                brought = hub_git._git(repo, "rev-list", "--no-merges", "{}..{}".format(p, c)).split()
                if brought and mine.issuperset(brought):
                    base = p
                    covered.update(hub_git._git(repo, "rev-list", "{}..{}".format(p, c)).split())
                    break
            else:
                return "the merge {} also brought in work that is not the ticket's".format(c[:9]), []
        steps.append((base, c))
    return None, steps


def back_out(repo: str | Path, key: str, sha: str | None = None, look: bool = False) -> tuple[str | None, str, list[str]]:
    """Take ticket `key`'s whole work out of the checkout's branch by one new commit that names each of its commits:
    (None, that commit, the commits). All of it or nothing: (why not, "", the commits), and the checkout is as it was.
    `look`: only say what it would take out. Unlike the hub's own undo it drops nobody's unsaved changes."""
    commits = ticket_work(repo, key, sha)
    if not commits:
        return "nothing of {} is left on this branch".format(key), "", []
    head = hub_git._git(repo, "rev-parse", "HEAD")
    why, steps = _steps_of(repo, commits)
    if not why:
        why, tree = _without(repo, head, steps)
    if why:
        return why, "", commits
    touched = set(hub_git._git(repo, "diff", "--name-only", "-z", head, tree).split("\0")) - {""}
    if not touched:
        return "later work already took its changes out", "", commits
    unsaved = dirty_files(repo, touched)
    if unsaved:
        return "unsaved changes in " + ", ".join(unsaved), "", commits
    if look:
        return None, "", commits
    rc, new, err = hub_git._git_run(repo, "commit-tree", tree, "-p", head, "-m", "revert: back out {}\n\nBy hand, all of it.\n\n{}\n".format(
        key, "\n".join("Undoes: " + c for c in commits)))
    if rc != 0:
        return "git commit-tree failed: " + hub_base.firstline(err), "", commits
    with hub_kinds.of(repo).closed_for_git(repo):
        rc, out, err = hub_git._git_run(repo, "merge", "--ff-only", "--quiet", new.strip(), timeout=300)
    return ("git merge --ff-only of the revert failed: " + hub_base.firstline(err or out), "", commits) if rc != 0 else (
        None, new.strip(), commits)


def _revert_of(repo: str | Path, before: str, sha: str) -> str:
    """The newest revert on the checkout's branch that backs out the landing before..sha, or ''."""
    return (hub_git._git(repo, "log", "-1", "--format=%H", "--fixed-strings",
                         "--grep=Undoes-landing: {}..{}".format(before, sha), "{}..HEAD".format(sha)) or "").strip()


def _undo_patch(repo: str | Path, sha: str) -> str:
    """Where a back-out of `sha` keeps the main folder's own changes to the files it had to drop: in the checkout's
    git folder, out of the work tree."""
    rc, path, _ = hub_git._git_run(repo, "rev-parse", "--path-format=absolute", "--git-path",
                           "sb-hub/undo-{}.patch".format(sha[:12]), timeout=10)
    return path if rc == 0 and path else str(Path(repo) / ".git" / "sb-hub" / "undo-{}.patch".format(sha[:12]))


def _drop_for_revert(repo: str | Path, touched: set[str], patch: str | Path) -> list[str]:
    """Tracked files with unsaved changes in the main folder (Unity rewrites some by itself: the Inconsolata SDF atlas
    on 2026-11-22, sk4te/level-popit#1418) that the revert changes: their changes are added to `patch`, then the files
    are put back to HEAD, so the fast-forward meets them clean. The revert's copy is the one that stays; a dirty file
    the revert does not change is left as it is. The files dropped."""
    hit = [f for f in dirty_files(repo) if f in touched]
    if not hit:
        return []
    rc, out, _ = hub_git._git_run(repo, "diff", "HEAD", "--binary", "--", *hit, timeout=60, strip=False)
    if rc != 0:
        return []  # nothing dropped when its changes could not be read: the merge says what blocks it
    try:
        Path(patch).parent.mkdir(parents=True, exist_ok=True)
        with open(patch, "a", encoding="utf-8") as f:
            f.write(out)
    except OSError:
        return []  # nothing dropped when its changes could not be kept: the merge says what blocks it
    hub_git._git_run(repo, "checkout", "HEAD", "--", *hit, timeout=120, lock_wait=hub_git.UNDO_LOCK_WAIT)
    return hit


def dropped_of(repo: str | Path, revert: str | None) -> str:
    """The main-folder files whose own changes the revert commit `revert` dropped, and the patch keeping them: a
    sentence for a ticket's note, '' when it dropped none."""
    body = hub_git._git(repo, "log", "-1", "--format=%B", revert) if revert else ""
    files = re.findall(r"^" + hub_git.DROPPED + r"(.+)$", body, re.M)
    kept = re.findall(r"^Dropped-kept-in: (.+)$", body, re.M)
    if not files:
        return ""
    return ("\nThe main folder's own changes to {} (Unity's copy) were dropped for the revert's; they are kept in "
            "{}.".format(", ".join(files), kept[-1] if kept else "no patch"))


def undone(repo: str | Path, revert: str | None, own: Iterable[str] = ()) -> list[str]:
    """The commits the revert `revert` names on its `Undoes:` lines, oldest first, without `own` (the Unity stage's)."""
    body = hub_git._git(repo, "log", "-1", "--format=%B", revert) if revert else ""
    return [c for c in reversed(re.findall(r"^Undoes: ([0-9a-f]{40})$", body, re.M)) if c not in set(own)]


def put_back(repo: str | Path, tree: str | Path | None, branch: str | None, revert: str,
             commits: Sequence[str]) -> str | None:
    """After a back-out (rule 4: by name, never a range): the ticket's branch cut afresh at `revert` in `tree`, then
    `commits` (its landed ones, oldest first) picked onto it by id, so the next try and landing carry the work again.
    A landing that holds a merge, the hub's or one made by hand, cannot be picked commit by commit: its own change goes
    back as one commit. None, or why not. A branch that already holds the revert is left as it is."""
    if not tree or not branch or not commits:
        return None
    tip = hub_git.layer_tip(repo, branch)
    if tip and hub_git._git_run(repo, "merge-base", "--is-ancestor", revert, tip)[0] == 0:
        return None  # put back already
    if tip and hub_git._git_run(repo, "merge-base", "--is-ancestor", tip, revert)[0] != 0:
        return "its branch {} has commits the session branch lacks; it is kept as it is".format(branch)
    at, merged = revert, any(
        len(hub_git._git(repo, "log", "-1", "--format=%P", c).split()) > 1 for c in commits)
    if merged:
        why, at = _again_on(repo, revert, commits)
        if why:
            return why
    why = hub_git.make_tree(repo, tree, branch, at)
    if why:
        return "could not cut its branch at the revert: " + hub_base.firstline(why)
    if merged:
        return None
    rc, out, err = hub_git._git_run(tree, "cherry-pick", *commits, timeout=300)
    if rc == 0:
        return None
    hub_git._git_run(tree, "cherry-pick", "--abort")
    return "git cherry-pick of its commits onto the revert failed: " + hub_base.firstline(err or out)


def _again_on(repo: str | Path, revert: str, commits: Sequence[str]) -> tuple[str | None, str]:
    """(None, a commit on top of `revert`) with all the backed-out landing changed on main, the settled conflict
    included, under its newest `Ticket:` commit's message; or (why not, "")."""
    mark = re.search(r"^Undoes-landing: (\w+)\.\.(\w+)$", hub_git._git(repo, "log", "-1", "--format=%B", revert), re.M)
    own = [hub_git._git(repo, "log", "-1", "--format=%B", c) for c in reversed(commits)
           if len(hub_git._git(repo, "log", "-1", "--format=%P", c).split()) < 2]
    if not mark or not own:
        return "the revert {} does not name the landing it undid".format(revert[:9]), ""
    before, sha = mark.groups()
    rc, out, err = hub_git._git_run(repo, "merge-tree", "--write-tree", "--merge-base", before, revert, sha)
    if rc != 0:
        return "its change does not apply onto the revert: " + hub_base.firstline(err or out), ""
    rc, new, err = hub_git._git_run(repo, "commit-tree", out.split()[0], "-p", revert, "-m",
                                    next((m for m in own if re.search(r"^Ticket: ", m, re.M)), own[0]))
    return (None, new.strip()) if rc == 0 else ("git commit-tree failed: " + hub_base.firstline(err), "")


def undo_landing(landing: Mapping[str, Any], why: str) -> str | None:
    """A landing's revert in the checkout, then its commits put back on its branch: None, or why not."""
    repo, own = landing["repo"], landing.get("own") or ()
    err, new = revert_landing(repo, landing["before"], landing["sha"], why, own)
    if err:
        return err
    new = new or _revert_of(repo, landing["before"], landing["sha"])
    return put_back(repo, landing.get("tree"), landing.get("branch"), new, undone(repo, new, own)) if new else None


def main_backed_out(landing: Mapping[str, Any]) -> bool:
    """True when the main folder no longer holds the landing: its revert (revert_landing's `Undoes-landing:` line) is on
    the checkout's branch after it, or it never reached the branch. undo_landing can fail after that, putting the work
    back on its branch (2026-11-22, sk4te/build-mode#1390): the main folder is clean of it then, so a lock kept for a broken
    main folder has nothing left to guard."""
    repo, before, sha = landing["repo"], landing["before"], landing["sha"]
    head = hub_git._git(repo, "rev-parse", "HEAD")
    if not head:
        return False
    if hub_git._git_run(repo, "merge-base", "--is-ancestor", sha, head)[0] != 0:
        return True
    if before == sha and not landing.get("own"):
        return True
    return bool(_revert_of(repo, before, sha))


# A landing whose undo still failed (ticket 192) no longer keeps the repo's Unity lock: on 2026-11-22 that held every
# sk4te ticket for the owner (level-popit#1418 at 14:50, looks#1439 at 19:48). Its map waits, and so does any ticket
# whose paths touch the files the landing changed; the repo's other maps go on. The owner is asked once.
# queue["undo_failed"][key] = {repo, map, files, before, sha, own, err, at, asked}
UNDO_HELD = ("Its map {} waits for you, and so does any ticket touching its files; the rest of the repo goes on "
             "and the {} lock is free. Fix the main folder, then answer the hub's question.")
UNDO_GO_ON = "I fixed the main folder: go on"
UNDO_LEAVE = "Leave it, morning"
UNDO_ASK_WAIT = 12 * 3600


class UndoFailedRecord(TypedDict):
    """One failed back-out in queue["undo_failed"][key], as hold_undo writes it and undo_hold reads it."""
    repo: str
    map: str
    files: list[str]
    before: str
    sha: str
    own: list[str]
    err: str
    at: float
    asked: str | None


def hold_undo(hub: Hub, landing: Mapping[str, Any], err: str) -> UndoFailedRecord:
    """The undo of `landing` failed with `err`: the repo's lock is let go (and any landing lock it held), and
    the landing is kept in the queue's `undo_failed`, so its map and the tickets that touch its files wait while the
    rest of the repo goes on; the owner is asked once, with UNDO_LEAVE the default. The record (see undo_hold)."""
    repo, key = str(landing["repo"]), landing["key"]
    files = sorted({f for f in "\n".join(
        [hub_git._git(repo, "diff", "--name-only", landing["before"], landing["sha"])] +
        [hub_git._git(repo, "show", "--name-only", "--format=", c) for c in landing.get("own") or ()]).split() if f})
    hub.unlock(hub_kinds.of(repo).lock(repo), hub_git._landing_by(landing))
    with hub._lock:
        q = hub._data["queue"]
        old = (q.get("undo_failed") or {}).get(key) or {}
        rec: UndoFailedRecord = {"repo": repo, "map": sbqueue.map_of(key), "files": files, "before": landing["before"],
                                 "sha": landing["sha"], "own": list(landing.get("own") or ()),
                                 "err": hub_base.firstline(err)[:300], "at": hub.now(), "asked": old.get("asked")}
        q.setdefault("undo_failed", {})[key] = rec
        q["version"] += 1
        hub._save()
    if not rec["asked"]:
        text = ("{} could not be backed out of {}'s main folder: {}\nIts map {} waits, and so does any ticket that "
                "touches {}; the repo's other maps go on and the Unity lock is free. Fix the main folder (back it out "
                "or keep it), then say go on.").format(key, Path(repo).name, rec["err"], rec["map"],
                                                      ", ".join(files[:5]) + (" and more" if len(files) > 5 else "")
                                                      or "its files")
        got = hub.ask("sb-hub", text, [UNDO_LEAVE, UNDO_GO_ON], UNDO_LEAVE, UNDO_ASK_WAIT)
        with hub._lock:
            cur = (hub._data["queue"].get("undo_failed") or {}).get(key)
            if cur is not None:
                cur["asked"] = rec["asked"] = got["id"]
                hub._data["queue"]["version"] += 1
                hub._save()
        threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: {} could not be backed out; "
                         "only its map waits".format(Path(repo).name, key))).start()
    return rec


def undo_free(q: Mapping[str, Any], items: list[_Item]) -> list[_Item]:
    """`items` without those of a map whose landing could not be backed out (queue["undo_failed"])."""
    held = {rec.get("map") for rec in (q.get("undo_failed") or {}).values()}
    return [i for i in items if sbqueue.map_of(i["key"]) not in held] if held else items


def undo_hold(q: Mapping[str, Any], repo: str | Path, key: str,
              paths: Sequence[str] | None) -> tuple[str, str] | None:
    """(the failed landing's key, why) when a ticket of `repo` must wait for a landing whose undo failed: it is of
    that landing's map, or its `paths` touch that landing's files (a ticket naming no path touches all); else None.
    `paths` None: the map alone counts (a job or a ticket whose paths are not known)."""
    for k, rec in sorted((q.get("undo_failed") or {}).items()):
        if rec.get("repo") != str(repo):
            continue
        if sbqueue.map_of(key) == rec.get("map") and k != key:
            return k, "its map waits: {} could not be backed out of the main folder".format(k)
        if paths is not None and k != key and hub_git.paths_overlap(paths, rec.get("files") or []):
            return k, "touches {}, which {} left in the main folder (its undo failed)".format(
                hub_git.shared_path(paths, rec.get("files") or []), k)
    return None


REPLAY_FAILED = ("the main folder is backed out, but its work could not be put back on its branch ({}): {}\nThe {} "
                 "lock was given back, as the main folder no longer holds the work.")


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_base  # noqa: E402
import hub_git  # noqa: E402
import hub_http  # noqa: E402
import hub_kinds  # noqa: E402
