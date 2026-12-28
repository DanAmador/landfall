# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The committed project file and its command protocol."""
from __future__ import annotations

import os
import re
import subprocess
import tomllib
from pathlib import Path, PurePosixPath
from typing import Literal, NamedTuple, NotRequired, TypedDict, cast, get_type_hints

import hub_agents
import hub_git
import hub_providers

PROJECT_FILE = ".sb/project.toml"
COMMAND_TIMEOUT = 120.0


class ToolRun(TypedDict, total=False):
    ready: str
    busy: str
    before_git: str
    after_git: str
    restart: str


class Tool(TypedDict, total=False):
    name: str
    lock: str
    reads: list[str]
    run: ToolRun


class Turn(TypedDict, total=False):
    minutes: int
    each: int
    long: int


class Texts(TypedDict, total=False):
    worker: str
    turn: str
    review: str


class Elsewhere(TypedDict, total=False):
    shell: str
    ready: str
    before_update: str
    after_update: str
    leave: list[str]
    stays_here: list[str]


class Project(TypedDict):
    version: Literal[1]
    tool: NotRequired[Tool]
    turn: NotRequired[Turn]
    texts: NotRequired[Texts]
    elsewhere: NotRequired[Elsewhere]


class ProjectError(ValueError):
    def __init__(self, repo: str | Path, line: int, reason: str) -> None:
        super().__init__(f"{Path(repo) / PROJECT_FILE}:{line}: {reason}")


def _line_of(source: str, path: tuple[str, ...]) -> int:
    """Find the first complete TOML statement containing the key, including quoted/dotted and inline keys."""
    prefix = ""
    start = 1
    for number, line in enumerate(source.splitlines(keepends=True), 1):
        prefix += line
        try:
            value: object = tomllib.loads(prefix)
        except tomllib.TOMLDecodeError:
            continue
        for key in path:
            if not isinstance(value, dict) or key not in value:
                break
            value = value[key]
        else:
            return start
        start = number + 1
    return 1


def _validate(repo: str | Path, source: str, row: dict[str, object], schema: type, path: tuple[str, ...] = ()) -> None:
    fields = get_type_hints(schema)
    for key, value in row.items():
        at = (*path, key)
        name = ".".join(at)
        expected = fields.get(key)
        reason = ""
        if expected is None:
            reason = f"unknown name {name}"
        elif expected == Literal[1]:
            if type(value) is not int or value != 1:
                reason = "version must be 1"
        elif expected is int:
            if type(value) is not int or value <= 0:
                reason = f"{name} must be a positive integer"
        elif expected is str:
            if not isinstance(value, str) or not value.strip() or "\0" in value:
                reason = f"{name} must be nonempty text"
            elif path in (("tool", "run"), ("texts",)) or path == ("elsewhere",) and key in ("ready", "before_update", "after_update"):
                file = PurePosixPath(value)
                if file.is_absolute() or ".." in file.parts or not file.parts:
                    reason = f"{name} must name a file inside the project"
        elif expected == list[str]:
            if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
                reason = f"{name} must be an array of nonempty text"
        elif isinstance(value, dict):
            _validate(repo, source, value, expected, at)
        else:
            reason = f"{name} must be a table"
        if reason:
            raise ProjectError(repo, _line_of(source, at), reason)


def parse_project(repo: str | Path, source: str) -> Project:
    try:
        row = tomllib.loads(source)
    except tomllib.TOMLDecodeError as exc:
        # Python 3.13 puts the position in the message (3.14 also exposes lineno).
        match = re.search(r"\(at line (\d+), column \d+\)$", str(exc))
        line = int(match[1]) if match else source.count("\n") + 1
        raise ProjectError(repo, line, str(exc)) from exc
    _validate(repo, source, row, Project)
    if "version" not in row:
        raise ProjectError(repo, 1, "missing version")
    return cast(Project, row)


def load_project(repo: str | Path) -> Project | None:
    """Read the project file from local main, including when called in a ticket worktree."""
    try:
        code, out, error = hub_git._git_run(repo, "show", f"refs/heads/main:{PROJECT_FILE}", strip=False, timeout=10)
    except UnicodeDecodeError as exc:
        raise ProjectError(repo, exc.object[:exc.start].count(b"\n") + 1, "file must be UTF-8") from exc
    if code:
        if "does not exist in" in error or "exists on disk, but not in" in error or "invalid object name 'refs/heads/main'" in error:
            return None
        # A map can point at a plain folder; it has no committed project file.
        if "not a git repository" in error:
            return None
        raise ProjectError(repo, 1, error or "cannot read the file on main")
    return parse_project(repo, out)


class CommandAnswer(NamedTuple):
    status: Literal["yes", "not now", "no"]
    reason: str


def run_project_command(repo: str | Path, command: str, home: str | Path,
                        timeout: float = COMMAND_TIMEOUT) -> CommandAnswer:
    """Run a named executable in the trusted project's folder, with one combined output stream."""
    project = os.path.abspath(repo)
    if project not in hub_providers.read_trusted(home):
        return CommandAnswer("no", f"project is not trusted: {project}")
    if Path(command).is_absolute() or ".." in Path(command).parts:
        return CommandAnswer("no", "command must be inside the project")
    file = (Path(project) / command).resolve()
    if not file.is_relative_to(Path(project).resolve()):
        return CommandAnswer("no", "command must be inside the project")
    try:
        process = subprocess.Popen([str(file)], cwd=project, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, errors="replace", start_new_session=True)
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            hub_agents._kill_group(process, grace=1)
            output, _ = process.communicate()
            lines = output.splitlines()
            return CommandAnswer("not now", lines[-1] if lines else f"timed out after {timeout:g} s")
    except OSError as exc:
        return CommandAnswer("no", str(exc))
    lines = output.splitlines()
    status: Literal["yes", "not now", "no"] = "yes" if process.returncode == 0 else "not now" if process.returncode == 75 else "no"
    return CommandAnswer(status, lines[-1] if lines else "")
