"""Every run the hub knows of, for History: the queue's finished ticket items plus the vault's run folders
(wayfinder/<project>/runs/<folder>/<NNN>.md, <NNN>.log, <NNN>-media/). sbhub.py serves the answers at api/runs and
api/run; this file only reads, it writes nothing. A log or picture of an old run may lie beside the vault, in the
same layout (`kept`)."""
import json
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import hub_outcomes

QUIET = ("done", "unproven", "already_done")  # its work is there: no reason to give
MEDIA_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".webm"}
MEDIA_MAX = 6
MEDIA_BYTES = 8 << 20
LOG_SHOWN = 256 << 10  # the end of a log that api/run carries


def moved(vault, path):
    """Where `path`, a file or folder of the vault, lies once moved out: "<vault> Runs", beside the vault, in the same
    layout. None for a path that is not in the vault. Items and notes keep naming the vault's path."""
    vault = Path(vault)
    for root in (vault, vault.resolve()):
        try:
            return root.with_name(root.name + " Runs") / Path(path).relative_to(root)
        except ValueError:
            continue
    return None


def kept(vault, path):
    """Where a run's file is now: `path` itself, or where it was moved; `path` when it is at neither."""
    if not path or os.path.exists(path):
        return path
    there = moved(vault, path)
    return str(there) if there is not None and there.exists() else path


def plain_reason(note, outcome):
    """A run's reason in plain words, as the board says it (board.ts plainReason)."""
    first = next((l.strip() for l in (note or "").splitlines() if l.strip()), "")
    if not first:
        return "" if outcome in QUIET else ("skipped, no reason recorded" if outcome == "not_run" else "no reason recorded")
    if first.startswith("no commit after "):
        return "ended without a commit"
    m = re.fullmatch(r"check failed: (.+)", first)
    if m:
        cmd = m[1].strip()
        if cmd.startswith(("/", "~")):
            return "the {} check failed".format(re.sub(r"[-_]+", " ", re.sub(r"\.[a-z]+$", "", cmd.split()[0].split("/")[-1], flags=re.I)))
        return cmd + " failed"
    m = re.fullmatch(r"commits since the start touch files outside the ticket's paths: (.+)", first)
    if m:
        n = len([x for x in m[1].split(",") if x.strip()])
        return "it changed a file outside its list" if n == 1 else "it changed {} files outside its list".format(n)
    m = re.fullmatch(r"could not land: .*conflict.* in (\S+)", first)
    if m:
        return "its commits conflict with the branch in " + m[1].split("/")[-1]
    m = re.fullmatch(r"blocked: after (.+)", first)
    if m:
        return "waited on “{}”".format(m[1])
    if first.startswith("claimed: "):
        return "someone else had claimed it"
    m = re.fullmatch(r"no longer open: (dropped|resolved|closed): (.+)", first)
    if m:
        why = "its ticket was {} while it waited: {}".format(m[1], m[2])
        return why if len(why) <= 140 else why[:139] + "…"
    if first.startswith("no longer open"):
        return "its ticket was closed after it was queued"
    return first if len(first) <= 140 else first[:139] + "…"


def media_in(vault, folder, num):
    """The sorted names of a run's pictures and clips. Some may be moved while one that a note shows stays: both count."""
    d = Path(folder) / "{}-media".format(int(num))
    return sorted({p.name for at in (d, moved(vault, d)) if at is not None and at.is_dir() for p in at.iterdir()
                   if p.suffix.lower() in MEDIA_TYPES and p.is_file() and p.stat().st_size <= MEDIA_BYTES})[:MEDIA_MAX]


def media_folder(vault, folder, num):
    """The folder of a run's pictures: the vault's, or the one they were moved to when none is left in the vault."""
    d = Path(folder) / "{}-media".format(int(num))
    there = moved(vault, d)
    return there if there is not None and there.is_dir() and not (d.is_dir() and any(d.iterdir())) else d


def _uri(path):
    """The obsidian://open?path= link of a file that exists, else None (the TypeScript server renames it by vault)."""
    try:
        return "obsidian://open?path=" + quote(str(Path(path).resolve(strict=True)), safe="") if Path(path).exists() else None
    except OSError:
        return None


def _ticket_file(vault, map_, num):
    issues = Path(vault) / "wayfinder" / map_ / "issues"
    found = sorted(p for d in (issues, issues / "done") for p in d.glob("{:03d}[ -]*.md".format(num)))
    return found[0] if found else None


def _links(vault, key, folder, log):
    m = re.fullmatch(r"(.+)#(\d+)", key)
    ticket = _ticket_file(vault, m[1], int(m[2])) if m else None
    num = int(m[2]) if m else 0
    return {"ticket": _uri(ticket) if ticket else None,
            "map": _uri(ticket.parent.parent / "map.md") if ticket and ticket.parent.name == "issues"
            else (_uri(ticket.parent.parent.parent / "map.md") if ticket else None),
            "board": None,
            "report": _uri(Path(folder) / "{}.md".format(num)) if folder and m else None,
            "log": _uri(log) if log else None}


def _hub_checks(text):
    """The checks the hub appended to a report (`## Hub checks`): [{cmd, code, secs, tail}], and `not_judged` on one
    that said so."""
    m = re.search(r"^## Hub checks[^\n]*\n(.*?)(?=^## |\Z)", text or "", re.M | re.S)
    out = []
    if not m:
        return out
    for c in re.finditer(r"^- `(.+?)`: (timed out|exit (-?\d+))(, not judged)?, ([\d.]+) s\n(?:\n  ```\n(.*?)\n  ```)?", m[1], re.M | re.S):
        tail = "\n".join(l[2:] if l.startswith("  ") else l for l in (c[6] or "").splitlines())
        out.append({"cmd": c[1], "code": None if c[3] is None else int(c[3]), "secs": float(c[5]), "tail": tail,
                    **({"not_judged": next((l for l in reversed(tail.splitlines()) if "NOT JUDGED" in l), "")} if c[4] else {})})
    return out


def _from_report(text):
    """(title, commit, outcome, reason) a run's report says: its heading, `Commit: sha`, and the hub's verdict."""
    title = ""
    h = re.search(r"^#\s+(?:\d+\s*[:.–-]\s*)?(.+?)\s*$", text or "", re.M)
    if h:
        title = h[1]
    commit = re.search(r"^Commit:\s*`?([0-9a-f]{7,40})", text or "", re.M | re.I)
    verdict = re.search(r"^Checked by the sb hub at [\d: -]+: (passed|failed: .+?)(?:, commit ([0-9a-f]+))?\.\s*$", text or "", re.M)
    outcome, reason, sha = "unknown", "", commit[1] if commit else None
    if verdict:
        outcome = "done" if verdict[1] == "passed" else "failed"
        reason = "" if outcome == "done" else verdict[1][len("failed: "):]
        sha = sha or verdict[2]
    return title, sha, outcome, reason


_READ = {}  # vault -> {a report's path: ((its mtime, its size), what _from_report said)}: most are old and never change


def _numbered(folder):
    """{(run number, "md" or "log"): its entry} of the run files in `folder`; {} for no such folder."""
    try:
        with os.scandir(folder) as d:
            return {(int(m[1]), m[2]): e for e in d if (m := re.fullmatch(r"(0|[1-9]\d*)\.(md|log)", e.name))}
    except OSError:
        return {}


def _vault_runs(vault):
    """{key: run-ish dict} for every NNN.md or NNN.log in wayfinder/<project>/runs/<folder>/. A report is read once and
    again when it changed: the page asks for the list each time it opens, and there are thousands."""
    out, known, read = {}, _READ.get(str(vault), {}), {}
    for folder in sorted(Path(vault).glob("wayfinder/*/runs/*")):
        here, there = _numbered(folder), moved(vault, folder)
        gone = _numbered(there) if there is not None else {}
        if not (here or gone):
            continue
        project = folder.parent.parent.name
        effort = re.sub(r"^\d{4}-\d\d-\d\d-", "", folder.name)
        for n in {n for n, _ in (*here, *gone)}:
            md, log = here.get((n, "md")), here.get((n, "log")) or gone.get((n, "log"))
            file = md or log
            if file is None:
                continue
            try:
                st = file.stat()
                said = ("", None, "unknown", "")
                if md is not None:
                    mark = (st.st_mtime_ns, st.st_size)
                    was = known.get(md.path)
                    said = was[1] if was and was[0] == mark else _from_report(
                        Path(md.path).read_text(encoding="utf-8", errors="replace"))
                    read[md.path] = (mark, said)
            except OSError:
                continue
            title, sha, outcome, reason = said
            key = "{}/{}#{}".format(project, effort, n)
            out[key] = {"key": key, "folder": str(folder), "num": n, "title": title, "commit": sha, "outcome": outcome,
                        "reason": reason, "ended": st.st_mtime,
                        "log": str(folder / "{}.log".format(n)) if log is not None else None}  # the vault's path, wherever it is
    _READ[str(vault)] = read
    return out


def _run(vault, key, item, vr):
    """One Run of the answer, from the queue item (its fields win) and the vault's folder (its fills the gaps)."""
    item, vr = item or {}, vr or {}
    m = re.fullmatch(r"(.+)#(\d+)", key)
    map_, num = (m[1], int(m[2])) if m else ("", 0)
    folder = item.get("run") or vr.get("folder")
    log = item.get("log") or vr.get("log")
    state = item.get("state")
    # an item from before outcomes is read the way the hub would name it now
    outcome = item.get("outcome") or hub_outcomes.finished_outcome(item) or vr.get("outcome") or "unknown"
    note = item.get("note") if item else vr.get("reason", "")
    started, ended = item.get("started"), item.get("ended") or vr.get("ended")
    return {"key": key, "title": item.get("title") or vr.get("title") or "{} ticket {}".format(map_, num),
            "project": map_.split("/")[0] if "/" in map_ else map_.split("-")[0], "map": map_,
            "outcome": outcome, "reason": plain_reason(note, outcome) if outcome not in QUIET and (outcome != "unknown" or note) else "",
            "account": item.get("runner") or item.get("agent"), "model": item.get("model"), "started": started, "ended": ended,
            "landed_at": item.get("landed_at"),  # its work is in the code, whatever its outcome says
            "refused": item.get("refused", 0), "refused_lines": item.get("refused_lines", []),
            "commit": item.get("commit") or vr.get("commit"), "tries": item.get("tries") or (1 if vr else 0),
            "pictures": item.get("media") or (media_in(vault, folder, num) if folder and num else []),
            "links": _links(vault, key, folder, log)}


def _finished(items):
    """{key: its finished ticket item}. A key can be in the list and in the log of cleared items: the newest end wins."""
    queue = {i["key"]: i for i in items if i.get("kind") == "ticket" and i.get("state") in hub_outcomes.FINISHED}
    for i in items:
        k = i.get("key")
        if k in queue and (i.get("ended") or 0) > (queue[k].get("ended") or 0):
            queue[k] = i
    return queue


def list_runs(vault, items, since=0, offset=0, limit=100, full=None):
    """{runs, total, offset, limit}: runs that ended after `since`, newest first, one page. Only the page's runs are
    built. `items` may be heads (key, kind, state, ended); `full(heads)` then gives the page's items whole, by key."""
    limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
    queue, vr = _finished(items), _vault_runs(vault)
    ends = {k: (queue.get(k) or {}).get("ended") or (vr.get(k) or {}).get("ended") or 0 for k in {*queue, *vr}}
    keys = sorted((k for k, at in ends.items() if at >= since), key=lambda k: (-ends[k], k))
    page = keys[offset:offset + limit]
    mine = {k: queue[k] for k in page if k in queue}
    if full is not None:
        mine = {**mine, **full(list(mine.values()))}
    return {"runs": [_run(vault, k, mine.get(k), vr.get(k)) for k in page], "total": len(keys), "offset": offset, "limit": limit}


def readable(text):
    """A worker's stream-json log as lines a person reads; a line that is not JSON stays as it is."""
    out = []
    for line in text.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        if not isinstance(d, dict):
            out.append(line)
        elif d.get("type") == "assistant":
            for b in (d.get("message") or {}).get("content") or []:
                if b.get("type") == "text" and b.get("text", "").strip():
                    out.append(b["text"].strip())
                elif b.get("type") == "tool_use":
                    arg = next((str(v) for v in (b.get("input") or {}).values() if isinstance(v, (str, int))), "")
                    out.append("→ {} {}".format(b.get("name", "tool"), arg.splitlines()[0][:160] if arg else "").rstrip())
        elif d.get("type") == "result" and isinstance(d.get("result"), str):
            out.append("result: " + d["result"].strip())
        elif d.get("event") == "step_update" and isinstance(d.get("step_update"), dict):
            su = d["step_update"]
            if su.get("step_type") == "agent_response" and (su.get("text_delta") or "").strip():
                out.append(su["text_delta"].strip())
            elif su.get("step_type") == "tool" and su.get("state") == "ACTIVE":
                ti = su.get("tool_info") or {}
                arg = _tool_arg(su.get("tool_name"), ti.get("parameters"))
                out.append("→ {} {}".format(su.get("tool_name") or ti.get("name") or "tool", arg[:160]).rstrip())
        elif d.get("event") == "result" and isinstance(d.get("result"), dict):
            res = d["result"].get("response") or d["result"].get("error")
            if isinstance(res, str) and res.strip():
                out.append(("result: " if d["result"].get("status") == "SUCCESS" else "error: ") + res.strip())
        elif isinstance(d.get("error"), str):
            out.append("error: " + d["error"])
    return "\n".join(out)


OWNER_SAYS = "Message from the owner, sent from the sb hub page:\n"  # sbhub.delivery's lead line
FEED_TEXT = 600  # the most of one sentence or tool result a feed event carries
FEED_ARG = 200  # the most of a tool's input a feed event carries


def _first(text, size):
    text = (text or "").strip()
    return text if len(text) <= size else text[:size].rstrip() + "…"


def _tool_arg(name, inp):
    """The one input of a tool call a person reads: a command, a path, a pattern, else the first plain value."""
    if not isinstance(inp, dict):
        return ""
    for k in ("command", "CommandLine", "file_path", "path", "Path", "TargetFile", "pattern", "url",
              "query", "Query", "toolSummary", "description", "prompt"):
        if isinstance(inp.get(k), str) and inp[k].strip():
            return _first(inp[k].strip().splitlines()[0], FEED_ARG)
    v = next((str(v) for v in inp.values() if isinstance(v, (str, int)) and str(v).strip()), "")
    return _first(v.splitlines()[0] if v else "", FEED_ARG)


def _result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def feed_events(text):
    """A worker's log as the live feed's events, oldest first. Each is a dict with `k`:
    say (the worker's own sentence), tool (a call: id, name, arg), result (id, ok, text), owner (a message from the
    owner it was handed), start (model), end (ok, text), line (anything not Claude's stream-json: Codex, agy, stderr).
    Empty thinking, pacing lines and heartbeats are left out."""
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError:
            out.append({"k": "line", "text": _first(line, FEED_TEXT)})
            continue
        if not isinstance(d, dict):
            out.append({"k": "line", "text": _first(line, FEED_TEXT)})
            continue
        t = d.get("type")
        if t == "assistant":
            for b in (d.get("message") or {}).get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and (b.get("text") or "").strip():
                    out.append({"k": "say", "text": _first(b["text"], FEED_TEXT)})
                elif b.get("type") == "tool_use":
                    out.append({"k": "tool", "id": b.get("id") or "", "name": b.get("name") or "tool",
                                "arg": _tool_arg(b.get("name"), b.get("input"))})
        elif t == "user":
            content = (d.get("message") or {}).get("content")
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    out.append({"k": "result", "id": b.get("tool_use_id") or "", "ok": not b.get("is_error"),
                                "text": _first(_result_text(b.get("content")), FEED_TEXT)})
        elif t == "system" and d.get("subtype") == "init":
            out.append({"k": "start", "model": d.get("model") or ""})
        elif t == "system" and d.get("subtype") == "hook_response":
            said = (d.get("stdout") or d.get("output") or "")
            if OWNER_SAYS.strip() in said:
                try:
                    o = json.loads(said)
                    said = (o.get("hookSpecificOutput") or {}).get("additionalContext") or o.get("reason") or said
                except (ValueError, AttributeError):
                    pass
                for part in said.split(OWNER_SAYS)[1:]:
                    out.append({"k": "owner", "text": _first(part, FEED_TEXT)})
        elif t == "result":
            res = d.get("result") if isinstance(d.get("result"), str) else ""
            out.append({"k": "end", "ok": d.get("subtype") == "success" and not d.get("is_error"),
                        "text": _first(res, FEED_TEXT)})
        elif t == "item.completed" and isinstance(d.get("item"), dict):  # codex exec --json
            it = d["item"]
            if it.get("type") == "agent_message" and (it.get("text") or "").strip():
                out.append({"k": "say", "text": _first(it["text"], FEED_TEXT)})
            elif it.get("type") == "command_execution":
                out.append({"k": "tool", "id": it.get("id") or "", "name": "Bash",
                            "arg": _first(str(it.get("command") or ""), FEED_ARG)})
                out.append({"k": "result", "id": it.get("id") or "", "ok": it.get("exit_code") in (0, None),
                            "text": _first(str(it.get("aggregated_output") or ""), FEED_TEXT)})
        elif d.get("event") == "init" and isinstance(d.get("init"), dict):  # agy -p --output-format stream-json
            out.append({"k": "start", "model": d["init"].get("model") or ""})
        elif d.get("event") == "step_update" and isinstance(d.get("step_update"), dict):
            su = d["step_update"]
            st = su.get("step_type")
            if st == "agent_response" and (su.get("text_delta") or "").strip():
                out.append({"k": "say", "text": _first(su["text_delta"], FEED_TEXT)})
            elif st == "tool":
                ti = su.get("tool_info") or {}
                tid = str(su.get("step_index") if su.get("step_index") is not None else "")
                tname = su.get("tool_name") or ti.get("name") or "tool"
                if su.get("state") == "ACTIVE":
                    out.append({"k": "tool", "id": tid, "name": tname, "arg": _tool_arg(tname, ti.get("parameters"))})
                elif su.get("state") == "DONE":
                    err = ti.get("error") or su.get("error")
                    out.append({"k": "result", "id": tid, "ok": not err,
                                "text": _first(str(err or ti.get("output") or ""), FEED_TEXT)})
        elif d.get("event") == "result" and isinstance(d.get("result"), dict):
            r = d["result"]
            out.append({"k": "end", "ok": r.get("status") == "SUCCESS",
                        "text": _first(str(r.get("response") or r.get("error") or ""), FEED_TEXT)})
        elif isinstance(d.get("error"), str):
            out.append({"k": "line", "text": _first("error: " + d["error"], FEED_TEXT)})
    return out


REPLIES_KEPT = 20  # a session's last replies, kept for its thread
REPLIES_FIRST = 1 << 20  # the end of a transcript read first; four times more while it holds too few replies
REPLIES_MOST = 64 << 20


class Replies:
    """The last REPLIES_KEPT replies of one session, read from its Claude Code transcript (a .jsonl that only grows).
    The first read takes the file's end, each later one only what was added. A file that is gone leaves what was kept;
    another file (the same agent in a new session) adds to it."""

    def __init__(self):
        self.path, self.offset, self.kept = None, 0, {}  # kept: message id -> {"id", "at", "parts": {line uuid: text}}

    def read(self, path):
        """Take in what `path` holds now; the replies, oldest first: [{id, at, text}]."""
        try:
            with open(path, "rb") as f:
                size = f.seek(0, os.SEEK_END)
                if path != self.path or size < self.offset:
                    self.path, self.offset = path, self._tail(f, size, path)
                elif size > self.offset:
                    f.seek(self.offset)
                    self.offset += self._take(f.read(size - self.offset), path)
        except OSError:
            pass
        return self.replies()

    def replies(self):
        rows = sorted(self.kept.values(), key=lambda r: r["at"])[-REPLIES_KEPT:]
        return [{"id": r["id"], "at": r["at"], "text": "\n\n".join(r["parts"].values())} for r in rows]

    def _tail(self, f, size, path):
        """Read the file's end, more of it until it holds enough replies; the offset of its last whole line's end."""
        span = REPLIES_FIRST
        while True:
            start = max(0, size - span)
            f.seek(start)
            data = f.read(size - start)
            skip = data.find(b"\n") + 1 if start else 0  # the read began inside a line
            before, self.kept = self.kept, {}
            used = self._take(data[skip:], path)
            enough = len(self.kept) >= REPLIES_KEPT or not start or span >= REPLIES_MOST
            self.kept = {**before, **self.kept} if enough else before
            if enough:
                self._trim()
                return start + skip + used
            span *= 4

    def _take(self, data, path):
        """Keep the replies in `data`; how many of its bytes are whole lines (one still being written waits)."""
        end = data.rfind(b"\n") + 1
        helper = os.path.basename(path).startswith("agent-")  # a subagent's own file: all of it is a side chain
        for line in data[:end].splitlines():
            if b'"assistant"' not in line:
                continue
            try:
                d = json.loads(line)
                if d["type"] != "assistant" or d.get("isSidechain") and not helper:
                    continue
                m = d["message"]
                if m.get("model") == "<synthetic>" and not d.get("isApiErrorMessage"):
                    continue  # a filler line Claude Code writes itself; an API error it writes is worth reading
                said = "\n\n".join(b["text"].strip() for b in m["content"] if b.get("type") == "text" and b["text"].strip())
                at = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
                rid = str(m.get("id") or d["uuid"])
                line_id = str(d.get("uuid") or at)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if said:  # one reply's blocks are lines of their own, sharing the message's id
                self.kept.setdefault(rid, {"id": rid, "at": at, "parts": {}})["parts"][line_id] = said
        self._trim()
        return end

    def _trim(self):
        for r in sorted(self.kept.values(), key=lambda r: r["at"])[:-REPLIES_KEPT]:
            del self.kept[r["id"]]


def find(vault, items, key):
    """(Run, folder, report text, log path) of one run, or None."""
    done, vr = _finished([i for i in items if i.get("key") == key]).get(key), _vault_runs(vault).get(key)
    if done is None and vr is None:
        return None
    item = next((i for i in items if i.get("key") == key and i.get("kind") == "ticket"), None)
    mine = vr if not (item and item.get("run")) else None
    folder = (item or {}).get("run") or (mine or {}).get("folder")
    log = (item or {}).get("log") or (mine or {}).get("log")
    return _run(vault, key, done, vr), folder, log, item


def detail(vault, items, key):
    """{run, checks, report, log}: what the run viewer shows. KeyError for a run nobody knows."""
    got = find(vault, items, key)
    if got is None:
        raise KeyError(key)
    run, folder, log, item = got
    num = int(key.rsplit("#", 1)[-1])
    report = None
    if folder and (Path(folder) / "{}.md".format(num)).is_file():
        report = (Path(folder) / "{}.md".format(num)).read_text(encoding="utf-8", errors="replace")
    checks = (item or {}).get("checks") or _hub_checks(report)
    text = None
    log = kept(vault, log)
    if log and Path(log).is_file():
        with open(log, "rb") as f:
            f.seek(0, 2)
            at = max(0, f.tell() - LOG_SHOWN)
            f.seek(at)
            data = f.read().decode("utf-8", "replace")
        text = readable(data[data.find("\n") + 1:] if at else data)
    return {"run": run, "checks": checks, "report": report, "log": text}


def media_file(vault, items, key, name):
    """The path of one of a run's pictures; KeyError for a name it does not have or one with a path in it."""
    got = find(vault, items, key)
    if got is None or not name or any(c in name for c in ("/", "\\", "..")):
        raise KeyError(name)
    run, folder, _, _ = got
    if not folder or name not in media_in(vault, folder, int(key.rsplit("#", 1)[-1])):
        raise KeyError(name)
    at = Path(kept(vault, Path(folder) / "{}-media".format(int(key.rsplit("#", 1)[-1])) / name))
    d, f = at.parent.resolve(), at.resolve()
    if f.parent != d or not f.is_file():
        raise KeyError(name)
    return f
