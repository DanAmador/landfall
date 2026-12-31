#!/usr/bin/env python3
# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The hub's own turn in a Unity stage: compile, commit the .meta files Unity made, play the worker's plain Play checks.

About half of the integrator's sessions fixed nothing: an agent sat in the one Editor for ten minutes to run commands
the worker had already written out, with the text each prints when it works. This runs those commands. It is a process of
its own, tracked like an agent (hub_unity.start_stage), so a Stop, a time limit and a restart of the hub meet it as they
meet one. When every check passed and they cover every In Play line, it writes the stage's report with `VERDICT: works`.
Otherwise an agent takes over, told what passed and what each failure printed; it plays none of what passed again.
What it found is kept in the run folder as <num>-hub-play.json (`read`)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import hub_editors
import hub_git
import hub_run

COMPILE = "tools/compile"  # the project's own command: refresh, compile, check; 0 clean, 1 broken, 2 not driven
NOT_DRIVEN = (2, 75)  # the exits that say the Editor could not be driven, not that the work is wrong
AGAIN_AFTER = float(os.environ.get("SB_HUB_PLAY_AGAIN") or 20)  # seconds before a command the Editor did not take is tried once more
PLAY_MINUTES = 15.0  # all checks together, as in the worker's brief; what does not fit is the agent's
KEEP_ALIVE = 240.0  # seconds between two lines in the log while a command says nothing: a silent run counts as hung
TAIL = 3000  # characters of an output the agent and the report get


def path(folder: str | Path, num: int | str) -> Path:
    return Path(folder) / "{}-hub-play.json".format(int(num))


def read(folder: str | Path, num: int | str) -> dict[str, Any]:
    """What the hub's turn found: {works, commit, compiled, compile, passed, failed, left}; {} when it wrote nothing."""
    try:
        got = json.loads(path(folder, num).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def say(text: str) -> None:
    print(time.strftime("%H:%M:%S ") + text, flush=True)


def run(cmd: Sequence[str], cwd: str, timeout: float) -> tuple[int, str]:
    """One command, its output kept whole. A command past `timeout` is asked to end, so its own clean-up leaves Play."""
    try:
        p = subprocess.Popen(list(cmd), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, errors="replace")
    except OSError as e:
        return 127, "{} did not start: {}".format(cmd[0], e)
    end = time.monotonic() + timeout
    while True:
        try:
            out, _ = p.communicate(timeout=max(0.1, min(KEEP_ALIVE, end - time.monotonic())))
            return p.returncode, out or ""
        except subprocess.TimeoutExpired:
            if time.monotonic() < end:
                say("still running")
                continue
        p.terminate()
        try:
            out, _ = p.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
        return 124, "{}\nstopped after {:g} s".format(out or "", timeout)


def driven(cmd: Sequence[str], cwd: str, timeout: float) -> tuple[int, str]:
    """`run`, once more when the Editor did not take the command: it may just have been busy."""
    code, out = run(cmd, cwd, timeout)
    if code in NOT_DRIVEN:
        say("the Editor did not take it; once more in {:g} s".format(AGAIN_AFTER))
        time.sleep(AGAIN_AFTER)
        code, out = run(cmd, cwd, timeout)
    return code, out


def new_metas(repo: str, before: str, sha: str) -> list[str]:
    """The .meta files Unity made for what the landing before..sha added, and for its new folders: untracked, each beside
    something the commit holds. Anyone else's untracked files are not among them."""
    mine: set[str] = set()
    for f in hub_git._git(repo, "diff", "--name-only", "-z", before, sha).split("\0"):
        while f and f != ".":
            mine.add(f)
            f = os.path.dirname(f)
    code, out, _ = hub_git._git_run(repo, "ls-files", "-z", "--others", "--exclude-standard", "--", "*.meta")
    return sorted(f for f in out.split("\0") if f and f[:-len(".meta")] in mine) if code == 0 else []


def commit_metas(spec: Mapping[str, Any]) -> list[str]:
    """Commit new_metas on the main folder. The code that was compiled is still the code there, so the compile kept for
    the commit before counts for this one too."""
    repo = spec["repo"]
    metas = new_metas(repo, spec["before"], spec["sha"])
    if not metas:
        return []
    was = hub_git._git(repo, "rev-parse", "HEAD")
    for args in (("add", "--", *metas), (
            "commit", "-q", "-m", "fix(integrate): add the meta files Unity made", "-m",
            "Ticket: {}/{:03d}".format(spec["map"], int(spec["num"])), "--", *metas)):
        code, _, err = hub_git._git_run(repo, *args)
        if code:
            raise RuntimeError("the .meta files could not be committed: " + err.strip())
    now = hub_git._git(repo, "rev-parse", "HEAD")
    if was in hub_run.clean_compiles(spec["compiles"]) and hub_git._git(repo, "rev-parse", now + "^") == was:
        with open(spec["compiles"], "a", encoding="utf-8") as f:
            f.write(json.dumps({"sha": now, "clean": True, "code": 0, "cmd": COMPILE, "at": time.time(),
                                "why": "only .meta files Unity made were added since " + was[:12]}) + "\n")
    return metas


def compile_once(spec: Mapping[str, Any]) -> tuple[int, str]:
    """The project's compile through hub_run.record_compile, so the hub trusts it for this commit and runs none after."""
    said: list[str] = []

    def go(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        code, out = driven(cmd, str(kw["cwd"]), 900)
        said.append(out)
        return subprocess.CompletedProcess(cmd, code, out, "")
    code = hub_run.record_compile(spec["compiles"], [*spec["prefix"], COMPILE], cwd=spec["repo"], run=go)
    return code, "".join(said)


def play(spec: Mapping[str, Any], found: dict[str, Any]) -> None:
    """Play every check that is plain, the shortest first, into found's passed, failed and left. Checks that share one
    run (`as check 1`) play once. Nothing is played after the Editor stops taking commands."""
    repo, done = spec["repo"], set(spec["skip"])
    text = hub_editors.checks_text(spec["report"])
    checks = [(chunk, c) for chunk, c in hub_editors.plain_checks(
        repo, found["commit"], text, spec["stays_here"], spec["folder"], here=not spec["device"]) if chunk not in done]
    found["left"] = [chunk for chunk, c in checks if c is None]
    ran: dict[tuple[str, ...], tuple[int, str, float]] = {}
    minutes, dead = 0.0, False
    for chunk, check in sorted(((x, c) for x, c in checks if c), key=lambda x: x[1].timeout):
        args = tuple(check.args)
        if args not in ran:
            minutes += hub_editors.minutes_of(chunk)
            if dead or minutes > PLAY_MINUTES:
                found["left"].append(chunk)
                continue
            say("playing: " + hub_editors.title_of(chunk))
            began = time.monotonic()
            code, out = driven([*spec["prefix"], *check.args], repo, check.timeout)
            ran[args] = (code, out, round(time.monotonic() - began, 1))
            print(out.rstrip()[-TAIL:], flush=True)
        code, out, secs = ran[args]
        works = code == 0 and hub_editors.prints_in_output(out, check.args, check.prints)
        say("{}: {} (exit {}, {:g} s)".format("works" if works else "does not", hub_editors.title_of(chunk), code, secs))
        dead = dead or code in NOT_DRIVEN
        found["passed" if works else "failed"].append(
            {"check": chunk, "code": code, "secs": secs, "output": out[-TAIL:].strip()})


def uncovered(spec: Mapping[str, Any], found: Mapping[str, Any]) -> list[int]:
    """The In Play lines, by number, that no passed check says it covers."""
    there = {n for c in [*spec["skip"], *(p["check"] for p in found["passed"])] for n in hub_editors.covers(c)}
    return [n for n in range(1, int(spec["lines"]) + 1) if n not in there]


def report_text(spec: Mapping[str, Any], found: Mapping[str, Any]) -> str:
    where = " on {}".format(spec["device"]) if spec["device"] else ""
    n = len(found["passed"])
    lines = ["## In plain words", "", "The hub compiled this{} and played its checks itself, with no agent: {}. Each printed "
             "what it prints when it works.{}".format(where, "{} passed".format(n) if n else "none was left to play", "".join(
                 " {} had already passed on another computer before it landed.".format(spec["passed_before"])
                 if spec["passed_before"] else "")), ""]
    for p in found["passed"]:
        lines += ["### " + hub_editors.title_of(p["check"]), "", "Exit 0 after {:g} s. It printed:".format(p["secs"]), "",
                  "~~~~", p["output"][-1200:] or "(nothing)", "~~~~", ""]
    if found.get("metas"):
        lines += ["Committed the {} .meta file(s) Unity made.".format(len(found["metas"])), ""]
    return "\n".join([*lines, "VERDICT: works", ""])


def main(argv: Sequence[str]) -> int:
    """`hub_play.py <spec.json>`: 0 when the stage works, 3 when an agent has to take over."""
    spec: dict[str, Any] = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    repo = spec["repo"]
    found: dict[str, Any] = {"works": False, "passed": [], "failed": [], "left": [], "device": spec["device"]}

    def keep() -> None:
        temp = path(spec["folder"], spec["num"]).with_suffix(".tmp")
        temp.write_text(json.dumps(found, indent=1), encoding="utf-8")
        os.replace(temp, path(spec["folder"], spec["num"]))
    try:
        say("compiling")
        code, out = compile_once(spec)
        found["commit"] = hub_git._git(repo, "rev-parse", "HEAD")
        if code:
            found["compile"] = {"code": code, "output": out[-TAIL:].strip()}
            say("it did not compile (exit {})".format(code))
            return 3
        if not spec["device"]:
            found["metas"] = commit_metas(spec)
            found["commit"] = hub_git._git(repo, "rev-parse", "HEAD")
        found["compiled"] = found["commit"] in hub_run.clean_compiles(spec["compiles"])
        keep()
        play(spec, found)
        found["uncovered"] = uncovered(spec, found)
        found["works"] = bool(found["compiled"] and (found["passed"] or spec["skip"])
                              and not (found["failed"] or found["left"] or found["uncovered"]))
        if found["works"]:
            Path(spec["out"]).write_text(report_text(spec, found), encoding="utf-8")
        say("everything works" if found["works"] else "an agent takes over")
        return 0 if found["works"] else 3
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as e:
        found["error"] = "{}: {}".format(type(e).__name__, e)
        say("an agent takes over: " + found["error"])
        return 3
    finally:
        keep()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
