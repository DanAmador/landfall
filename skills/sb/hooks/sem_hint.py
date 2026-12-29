#!/usr/bin/env python3
"""PostToolUse hook for Bash and Grep: after a plain grep for a code name, say where sem finds it.

An agent that searched files for `parseConfig` gets one more line beside its result: where parseConfig is defined, and
the sem command that shows its code and callers. It is a hint: the grep ran, nothing is refused or rewritten, and with
nothing sure to say the hook prints nothing. It stays silent when
  - the search was not for code names alone (a phrase, a regex, a log or a note), or read a pipe;
  - sem has no index of this checkout yet (the first one takes up to half a minute: never from a hook), is slow, or
    does not find the name;
  - this agent was already told of the name, or had HINTS hints.
Whatever goes wrong it exits 0 with no output. SB_SEM_HINT=0 turns it off."""
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HINTS = 5  # per agent: by then it knows, or does not want to
NAMES = 3  # looked up for one search
SHOWN = 3  # definitions listed for one name
SECONDS = 2
# grep's and rg's options whose value is the next word; the first two hold the pattern
PATTERN_OPTS = {"-e", "--regexp"}
VALUE_OPTS = {"-A", "-B", "-C", "-m", "-g", "-t", "-T", "-f", "-d", "-D", "-j", "-M", "-r", "--include", "--exclude",
              "--exclude-dir", "--glob", "--type", "--type-not", "--max-count", "--context", "--after-context",
              "--before-context", "--color", "--file"}
NOT_CODE = re.compile(r"\.(md|mdx|log|txt|out|jsonl?|ya?ml|toml|csv|tsv|lock|patch|diff|html|unity|prefab|asset|meta)$")
KEYWORD = r"(?:(?:async|export|public|private|static|def|class|function|func|fn|interface|struct|enum|type|const|void)\s+)"
NAME = re.compile(r"(?:\^\s*)?(?:\\b|\\<)?(" + KEYWORD + r"*)([A-Za-z_]\w{3,})(?:\\b|\\>)?\s*(?:\\?\(|\[\(\])?")


def code_names(pattern):
    """The names a search pattern looks for when it looks for nothing else, else []. A lone lower-case word counts only
    after a keyword (`def launch`): alone it may be prose."""
    out = []
    for part in re.split(r"\\?\|", pattern):
        m = NAME.fullmatch(part.strip())
        if not m or re.fullmatch(KEYWORD, m.group(2) + " ") or not (m.group(1) or re.search(r"[a-z0-9][A-Z]|[A-Za-z0-9]_[A-Za-z0-9]", m.group(2))):
            return []
        if m.group(2) not in out:
            out.append(m.group(2))
    return out


def segments(command):
    """[(words, whether it reads a pipe)] of each simple command in a shell line; [] when it cannot be split."""
    lex = shlex.shlex(command.replace("\\\n", " ").replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split, lex.commenters = True, ""
    out, words, piped = [], [], False
    try:
        for w in lex:
            if w and set(w) <= set("();|&"):
                out.append((words, piped))
                words, piped = [], w in ("|", "|&")
            else:
                words.append(w)
    except ValueError:
        return []
    return [s for s in out + [(words, piped)] if s[0]]


def grep_of(words):
    """(pattern, paths) of a grep, rg or git grep command line, else None."""
    while words and re.match(r"\w+=", words[0]):
        words = words[1:]
    if words[:2] == ["git", "grep"]:
        words = words[1:]
    if not words or os.path.basename(words[0]) not in ("grep", "egrep", "rg"):
        return None
    patterns, rest, i = [], [], 1
    while i < len(words):
        w = words[i]
        i += 1
        if w in PATTERN_OPTS or w in VALUE_OPTS:
            if w in PATTERN_OPTS and i < len(words):
                patterns.append(words[i])
            i += 1
        elif w == "--":
            rest += words[i:]
            break
        elif re.fullmatch(r"\d?(>>?|<)&?\S*|\d", w):  # a redirect, or the number before one
            i += w.endswith((">", "<"))
        elif not w.startswith("-"):
            rest.append(w)
    if not patterns and rest:
        patterns, rest = rest[:1], rest[1:]
    return ("|".join(patterns), rest) if patterns else None


def searches(event):
    """[(folder, names)] for each search of code names the tool call made."""
    given, cwd = event.get("tool_input") or {}, event.get("cwd") or os.getcwd()
    if event.get("tool_name") == "Grep":
        path = os.path.join(cwd, given.get("path") or ".")
        names = [] if NOT_CODE.search(given.get("glob") or path) else code_names(given.get("pattern") or "")
        return [(path, names)] if names else []
    out = []
    for words, piped in segments(re.split(r"<<-?\s*['\"]?\w", given.get("command") or "")[0]):
        if words[0] == "cd" and len(words) == 2:
            cwd = os.path.join(cwd, os.path.expanduser(words[1]))
            continue
        found = None if piped else grep_of(words)
        names = code_names(found[0]) if found else []
        paths = [os.path.join(cwd, os.path.expanduser(p)) for p in found[1]] if found else []
        if names and not any("$" in p or NOT_CODE.search(p) for p in paths):
            out.append((paths[0] if paths else cwd, names))
    return out


def checkout(path):
    """The git checkout `path` is in, or None."""
    p = Path(os.path.realpath(path))
    return next((str(d) for d in (p, *p.parents) if (d / ".git").exists()), None)


def indexed(root):
    """Whether sem has an index of checkout `root`: a folder named by the FNV-1a hash of its path."""
    h = 0xcbf29ce484222325
    for b in os.fsencode(root):
        h = ((h ^ b) * 0x100000001b3) & (2 ** 64 - 1)
    home = Path.home()
    base = os.environ.get("SEM_CACHE_DIR") or (
        os.path.join(os.environ["XDG_CACHE_HOME"], "sem", "repos") if os.environ.get("XDG_CACHE_HOME") else
        home / ("Library/Caches" if sys.platform == "darwin" else ".cache") / "sem" / "repos")
    return (Path(base) / "{:016x}".format(h) / "index.sem").is_file()


def told_file(event):
    who = "{}-{}".format(event.get("session_id"), event.get("agent_id") or "")
    return Path(tempfile.gettempdir()) / "sb-sem-hint-{}".format(os.getuid()) / hashlib.sha256(who.encode()).hexdigest()[:24]


def look_up(root, names):
    """{name: its definitions} as sem finds them in `root`; the names it does not find are left out."""
    r = subprocess.run(["sem", "find", "--json", "--", *names], cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, errors="replace", timeout=SECONDS)
    got = json.loads(r.stdout) if r.stdout.strip() else []
    by = {names[0]: got} if len(names) == 1 else {g["query"]: g["matches"] for g in got}
    return {n: d for n, d in by.items() if d}


def hint(event):
    """The text for the agent, or None."""
    if os.environ.get("SB_SEM_HINT") == "0" or not shutil.which("sem"):
        return None
    found = searches(event)
    if not found:
        return None
    memory = told_file(event)
    told = memory.read_text(encoding="utf-8").splitlines() if memory.is_file() else []
    if told.count("") >= HINTS:  # one empty line ends each hint
        return None
    for path, names in found:
        root, names = checkout(path), [n for n in names if n not in told][:NAMES]
        if not root or not names or not indexed(root):
            continue
        defs = look_up(root, names)
        if not defs:
            continue
        lines = []
        for name, places in defs.items():
            more = " and {} more".format(len(places) - SHOWN) if len(places) > SHOWN else ""
            lines.append("- {}: {}{}".format(name, ", ".join("{} {}:{}-{}".format(
                p["type"], p["file"], p["start_line"], p["end_line"]) for p in places[:SHOWN]), more))
        memory.parent.mkdir(mode=0o700, exist_ok=True)
        with open(memory, "a", encoding="utf-8") as f:
            f.write("\n".join(names) + "\n\n")
        one = next(iter(defs))
        return ("sem knows this code name:\n{}\nNext time ask sem first: `sem find {} --context` gives its code, callers "
                "and callees in one call (`--callers`: only who calls it). Keep grep for text that is not a name, or "
                "when sem misses.").format("\n".join(lines), one)
    return None


def main():
    try:
        event = json.load(sys.stdin)
        text = hint(event)
        if text:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}))
    except Exception:  # a hint never fails a session
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
