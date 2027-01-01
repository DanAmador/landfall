#!/usr/bin/env python3
"""This repo's per-ticket check: before landing, only the tests the changed paths reach; the full set once, after.

    python3 .sb/check.py          choose from SB_CHANGED (the paths the hub hands a check, one per line); with no
                                  SB_CHANGED at all (a worker, you), from what git says this branch changed
    python3 .sb/check.py --all    the full set (the after-landing check)
    python3 .sb/check.py --all --pages    only a third of it: the pages' checks with the board's browser specs, or
                                  --browser the other browser specs, or --python. GitHub runs each on its own machine
    python3 .sb/check.py --list   print the chosen commands and run nothing

Python:       a changed test file runs itself; a changed script runs the test files REACHES names for it, plus ALWAYS.
              A path under PYTHON_DIRS that REACHES does not name (a test helper, a new script) runs the whole suite.
Hub pages:    a path under skills/sb/hub runs types, lint, every quick test (vitest, about 20 s) and the build, plus
              the browser specs it changed and those that name what a changed page says (specs_for): what failed only
              after landing was mostly these. The whole browser suite (about 137 tests) runs after landing.
              A path of the contract also runs the Python tests that read it.
After landing: --landed runs the whole of each half the change can break (landed), --all both whatever changed.
Everything:   an empty SB_CHANGED, or a path under .sb, or package.json / pyrightconfig.json at the root.
Installs:     the tests that run a real pnpm install are skipped unless the Python line sets SB_TEST_INSTALLS=1, which
              it does for a changed package.json or skills/sb/hub/pnpm-lock.yaml (that runs the Python suite too), for
              an empty SB_CHANGED and for --all.
A path none of these covers (a doc, say) runs nothing. What only the full set catches is caught after landing: the hub
backs that landing out and the ticket goes back to its worker. The pnpm lines run one after another, and beside them,
at the same time, the Python tests: the hub gives one check line 30 minutes. A whole suite waits for any other full
run on this machine (tests/heavy_slot.py). Each command's output prints whole when it ends. Exit 0 when every chosen
command passed; else exit 1 after naming each command that failed and repeating its closing lines (a chain stops at its first)."""
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import heavy_slot  # noqa: E402

BROWSER = "pnpm --dir skills/sb/hub/packages/web exec playwright test"
QUICK = "pnpm --dir skills/sb/hub -r exec vitest run"
PNPM = [
    "pnpm --dir skills/sb/hub install --frozen-lockfile",
    "pnpm --dir skills/sb/hub typecheck",
    "pnpm --dir skills/sb/hub lint",
    QUICK,
    "pnpm --dir skills/sb/hub build",
]
PYTHON = ["python3 tests/run_parallel.py"]
PYTHON_INSTALLS = ["SB_TEST_INSTALLS=1 " + PYTHON[0]]
LOCK_FILE = "skills/sb/hub/pnpm-lock.yaml"
PYTHON_DIRS = ("skills/sb/scripts", "skills/sb/hooks", "skills/sb/templates", "mods", "tests", "bin", "install.sh", "skills/landfall", ".claude/launch.json", ".github")
HUB_DIRS = ("skills/sb/hub",)
E2E = "skills/sb/hub/packages/web/e2e/"
WEB = "skills/sb/hub/packages/web/src/"
CONTRACT = "skills/sb/hub/packages/contract/src/"
CONTRACT_TESTS = "contract_fixtures contract_keys queue_rules"
BIG_SPECS = ("board.spec.ts",)  # nearly half the browser suite by itself: after landing only, beside the rest
SPECS_MAX = 8  # browser specs a page's change runs before landing, those that say most of what it says first
EVERYTHING_DIRS = (".sb",)
EVERYTHING_FILES = ("package.json", "pyrightconfig.json")
# the layout page's section names, the types across every script, and no home folder of a person in any file
ALWAYS = "agents_page typed no_personal_paths"
# a script, or a folder of prompts: the tests/test_<name>.py files its behaviour shows in. Keep each to a minute or two
# (python3 tests/run_parallel.py --times t.tsv <files>); a script left out runs the whole suite.
REACHES = {
    ".claude/launch.json": "no_personal_paths",
    ".github/workflows/checks.yml": "ci",
    "bin/landfall": "landfall",
    "install.sh": "install landfall chat_guard ci",
    "skills/landfall": "landfall",
    "skills/sb/scripts/hub_agents.py": "hub_models hub_drivers harness_cost start_crash hub_relay",
    "skills/sb/scripts/hub_base.py": "contract_keys hub_log hub_pacing ticket_list_cache",
    "skills/sb/scripts/hub_bwrap.py": "hub_bwrap",
    "skills/sb/scripts/hub_caches.py": "hub_caches hub_drivers queue_rules hub_tidy",
    "skills/sb/scripts/hub_cli.py": "hub_cli hub_back_out run_ticket hub_land_all hub_editors landfall",
    "skills/sb/scripts/hub_events.py": "hub_events hub_stages safe_restart hub_stops hub_window",
    "skills/sb/scripts/hub_window.py": "hub_window",
    "skills/sb/scripts/hub_outcomes.py": "hub_outcomes hub_events hub_runner run_ticket contract_fixtures hub_runs",
    "skills/sb/scripts/hub_git.py": "hub_git hub_worktrees hub_branches hub_submodules hub_set_aside hub_tidy hub_layers",
    "skills/sb/scripts/hub_history.py": "hub_history",
    "skills/sb/scripts/hub_http.py": "hub safe_restart hub_try_feed hub_stops ticket_list_cache",
    "skills/sb/scripts/hub_kinds.py": "hub_kinds",
    "skills/sb/scripts/hub_project.py": "hub_project",
    "skills/sb/scripts/sbhub.py": "hub_cli hub_project",
    "skills/sb/scripts/hub_providers.py": "hub_providers",
    "skills/sb/scripts/hub_relay.py": "hub_relay hub_devices",
    "skills/sb/scripts/hub_devices.py": "hub_devices hub_relay hub_editors",
    "skills/sb/scripts/hub_editors.py": "hub_editors hub_play",
    "skills/sb/scripts/relay_worker.py": "hub_relay",
    "skills/sb/scripts/relay_vault.py": "hub_relay",
    "skills/sb/scripts/hub_play.py": "hub_play hub_unity_stage",
    "skills/sb/scripts/hub_quick.py": "hub_quick",
    "skills/sb/scripts/hub_rebuild.py": "hub_rebuild safe_restart hub_stops",
    "skills/sb/scripts/hub_run.py": "check_setup_wrong hub_back_out check_dirties_tracked sbmap_show_last hub_lock unlanded review_labels",
    "skills/sb/scripts/hub_runfiles.py": "hub_runfiles",
    "skills/sb/scripts/hub_state.py": "contract_keys hub_land_sweep hub_branches state_fast hub_stages hub_try_feed bundles hub_answers",
    "skills/sb/scripts/hub_supervisor.py": "contract_keys hub_land_sweep tick_steps hub_rows hub_pacing hub_kinds hub_integrator "
                                           "supervisor_parts",
    "skills/sb/scripts/hub_sup_base.py": "contract_keys tick_steps supervisor_parts hub_kinds hub_worktrees",
    "skills/sb/scripts/hub_sup_accounts.py": "supervisor_parts hub_pacing hub_charge hub_models",
    "skills/sb/scripts/hub_sup_landing.py": "supervisor_parts hub_land_sweep hub_chat_take run_ticket stuck_cases hub_stops hub_unity_stage hub_kinds",
    "skills/sb/scripts/hub_sup_mending.py": "supervisor_parts stuck_cases hub_undo hub_unity_checks unlanded hub_unity_stage hub_kinds",
    "skills/sb/scripts/hub_sup_bundles.py": "supervisor_parts bundles wave hub_kinds",
    "skills/sb/scripts/hub_sup_reviews.py": "supervisor_parts reviews review_labels wave hub_kinds",
    "skills/sb/scripts/hub_start_pass.py": "supervisor_parts queue_rules hub_layers bundles wave hub_kinds safe_restart",
    "skills/sb/scripts/hub_sup_starts.py": "supervisor_parts queue_rules hub_layers hub_pacing hub_kinds start_crash",
    "skills/sb/scripts/hub_undo.py": "hub_undo hub_back_out hub_unity_checks",
    "skills/sb/scripts/hub_unity.py": "hub_unity_checks hub_unity_down hub_unity_dialog hub_unity_stage hub_play",
    "skills/sb/scripts/hub_usage.py": "hub_models hub_codex_models hub_charge hub_pacing hub_window",
    "skills/sb/scripts/sbhub_lan.py": "hub_lan",
    "skills/sb/scripts/sbhub_mcp.py": "hub_mcp",
    "skills/sb/scripts/sbhub_widget_bridge.js": "hub_mcp",
    "skills/sb/scripts/sbhub_snapshot.py": "hub_snapshot",
    "skills/sb/scripts/sbmap.py": "tracker ticket_fields sbmap_ready sbmap_areas sbmap_guess_paths sbmap_names "
                                  "sbmap_show_last sbmap_check_repo sorting move uri close info map_blockers route "
                                  "lanes cross_map_blockers start_here",
    "skills/sb/scripts/sbinbox.py": "hub_queue hub_cli",
    "skills/sb/scripts/sbqueue.py": "queue_rules queue_ready queue_facts ready reviews check_setup_wrong repo_checks",
    "skills/sb/scripts/sbruns.py": "hub_runs hub_feed",
    "skills/sb/scripts/wiki_bridge.py": "wiki_bridge wiki_tickets",
    "skills/sb/hooks/guard_git.py": "guard_git chat_guard hub_guard hub_relay landfall",
    "skills/sb/hooks/sem_hint.py": "sem_hint",
    "skills/sb/hooks/install_chat_guard.py": "chat_guard",
    "skills/sb/templates": "hub_land_sweep queue_rules reviews search_rule start_crash bundles",
}


def python_for(paths):
    """The Python line these paths need: the test files they reach, the whole suite when one is not mapped, or none."""
    files = set()
    for p in paths:
        name = os.path.basename(p)
        if os.path.dirname(p) == "tests" and name.startswith("test_") and name.endswith(".py"):
            if (ROOT / p).is_file():  # else the change deleted it
                files.add(name)
        elif under(p, PYTHON_DIRS):
            said = REACHES.get(p) or REACHES.get(os.path.dirname(p))
            if not said:
                return PYTHON
            files |= {f"test_{n}.py" for n in said.split()}
        elif p.startswith(CONTRACT):
            files |= {f"test_{n}.py" for n in CONTRACT_TESTS.split()}
        else:
            continue
        files |= {f"test_{n}.py" for n in ALWAYS.split()}
    return [PYTHON[0] + " " + " ".join(sorted(files))] if files else []


def branch_changed(root=ROOT):
    """What this checkout changed since it left its session branch (.sb/branch), saved or not, one path per line; ""
    (everything runs) when git cannot say."""
    def git(*a):
        r = subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None
    try:
        branch = (root / ".sb" / "branch").read_text().strip()
    except OSError:
        return ""
    base = git("merge-base", "HEAD", branch)
    parts = [git("diff", "--name-only", base.strip()), git("ls-files", "--others", "--exclude-standard")] if base else [None]
    return "" if None in parts else "".join(parts).strip() or NOTHING


def said(text):
    """The words a page shows or a spec looks for: the quoted strings and the text between tags."""
    return {m.strip() for m in re.findall(r"""["'`>]([^"'`<>{}\n]{5,80})(?=["'`<{])""", text) if re.search("[A-Za-z]{4}", m)}


def specs_for(paths, root=ROOT):
    """The browser specs that look for words of a changed page, at most SPECS_MAX: a word few specs hold counts more,
    one in over three says nothing."""
    specs = {f.name: said(f.read_text(encoding="utf-8")) for f in sorted((root / E2E).glob("*.spec.ts")) if f.name not in BIG_SPECS}
    pages = [root / p for p in paths if p.startswith(WEB) and ".test." not in p and (root / p).is_file()]
    words = set().union(*(said(p.read_text(encoding="utf-8")) for p in pages)) if pages else set()
    held = {w: sum(w in s for s in specs.values()) for w in words}
    score = {n: sum(1 / held[w] for w in words & s if held[w] <= 3) for n, s in specs.items()}
    return sorted(sorted((n for n in specs if score[n] >= 0.5), key=lambda n: -score[n])[:SPECS_MAX])


def browser(root=ROOT):
    """The whole browser suite as two runs that go side by side, each with its own servers and folders."""
    rest = sorted(f.name for f in (root / E2E).glob("*.spec.ts") if f.name not in BIG_SPECS)
    return [f"SB_E2E_PART={part} {BROWSER} {' '.join(names)}" for part, names in (("big", BIG_SPECS), ("rest", rest))]


def everything(python=PYTHON_INSTALLS):
    return PNPM + browser() + python


def landed(changed):
    """After a landing: the whole of each half its paths can break. Pages: every browser spec, and the Python tests that
    read the hub's folder. Python: its whole suite, and the browser specs that run the real hub. The contract: both."""
    paths = [p.strip() for p in changed.splitlines() if p.strip()]
    if not paths or any(under(p, EVERYTHING_DIRS) or p in EVERYTHING_FILES or p == LOCK_FILE
                        or os.path.basename(p) == "package.json" for p in paths):
        return everything()
    pages = any(under(p, HUB_DIRS) for p in paths)
    python = any(under(p, PYTHON_DIRS) or p.startswith(CONTRACT) for p in paths)  # tests of the hub's own state read the contract
    out = PNPM + browser() if pages else []
    if python:
        if not pages:
            real = sorted(f.name for f in (ROOT / E2E).glob("*.spec.ts") if re.search(r"_hub\.py|SBHUB", f.read_text(encoding="utf-8")))
            out = [PNPM[0], BROWSER + " " + " ".join([*real, "steer.spec.ts"])]
        return out + PYTHON
    if pages:
        reads = sorted(f.name for f in (ROOT / "tests").glob("test_*.py") if re.search(
            r"skills/sb/hub|packages.{0,6}(?:contract|server|web)|TS_SERVER", f.read_text(encoding="utf-8")))
        out = out + [PYTHON[0] + " " + " ".join(reads)]
    return out


NOTHING = "(nothing changed)"  # a path no rule covers: "" means everything


def under(path, dirs):
    return any(path == d or path.startswith(d + "/") for d in dirs)


def choose(changed):
    """The commands for these changed paths (a string, one per line, or a list), in the order they run."""
    paths = [p.strip().removeprefix("./") for p in (changed.splitlines() if isinstance(changed, str) else changed)]
    paths = [p for p in paths if p]
    installs = not paths or any(p == LOCK_FILE or os.path.basename(p) == "package.json" for p in paths)
    python = PYTHON_INSTALLS if installs else PYTHON
    if not paths or any(under(p, EVERYTHING_DIRS) or p in EVERYTHING_FILES for p in paths):
        return everything(python)
    out = []
    if any(under(p, HUB_DIRS) for p in paths):
        out += PNPM
        specs = {p[len(E2E):] for p in paths if p.startswith(E2E) and p.endswith(".spec.ts")
                 and p[len(E2E):] not in BIG_SPECS and (ROOT / p).is_file()}
        specs = sorted(specs | set(specs_for(paths)))
        if specs:
            out.append(BROWSER + " " + " ".join(specs))
    return out + (python if installs else python_for(paths))


def heavy(cmds):
    """Whether these hold a whole suite, which waits for the machine's one slot."""
    return any("SB_E2E_PART=" in c or c in PYTHON + PYTHON_INSTALLS for c in cmds)


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
SUMMARY_LINES = 10


def closing_lines(text, limit=SUMMARY_LINES):
    """The lines of a failed command's output worth repeating at the very end: Playwright's failed-tests block,
    run_parallel.py's closing summary, or the last non-empty lines, at most `limit`."""
    lines = [ANSI.sub("", line).rstrip() for line in (text or "").splitlines()]
    lines = [line for line in lines if line.strip()]
    if not lines:
        return []
    for i in range(len(lines) - 1, -1, -1):
        m = re.match(r"^(packages/[^\s]+ test: )?(\s*)\d+ failed$", lines[i])
        if m:
            prefix = m.group(1) or ""
            indent = len(m.group(2))
            block = [lines[i]]
            for line in lines[i + 1:]:
                if not line.startswith(prefix):
                    break
                body = line[len(prefix):]
                if len(body) - len(body.lstrip()) > indent:
                    block.append(line)
                else:
                    break
            if len(block) > 1:
                return block[:limit]
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith("Slowest classes: "):
            return lines[i:][-limit:]
    return lines[-limit:]


def _run(cmd, shell):
    """Run one command, its stdout and stderr kept together, so commands running side by side print whole."""
    return subprocess.run(cmd, shell=shell, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors="replace")


def commands(argv, env):
    if "--all" in argv:
        big, rest = browser()
        parts = {"--pages": [*PNPM, big], "--browser": [rest], "--python": PYTHON_INSTALLS}
        return sum((parts[a] for a in argv if a in parts), []) or everything()
    if "--landed" in argv:
        return landed(env.get("SB_CHANGED", ""))
    return choose(env["SB_CHANGED"] if "SB_CHANGED" in env else branch_changed())


def main(argv, env=None, run=_run, out=sys.stdout, err=sys.stderr):
    env = os.environ if env is None else env
    cmds = commands(argv, env)
    if "--list" in argv:
        print("\n".join(cmds), file=out)
        return 0
    if not cmds:
        print("check.py: no changed path reaches a check; nothing to run", file=out)
    first = [c for c in cmds if c == PNPM[0]]  # the packages: every other pnpm line needs them
    pages = [c for c in cmds if c.startswith("pnpm ") and c not in first]
    side = [c for c in cmds if c not in first + pages]
    lock, failed = threading.Lock(), []

    def chain(todo):
        for cmd in todo:
            with lock:
                print(f"check.py: running {cmd}", file=out, flush=True)
            r = run(cmd, shell=True)
            with lock:
                text = getattr(r, "stdout", None)
                if text:
                    print(text, end="" if text.endswith("\n") else "\n", file=out, flush=True)
                if r.returncode != 0:
                    failed.append((cmd, text or ""))
                    return

    def packages():
        chain(first)
        if not failed or not any(c == PNPM[0] for c, _ in failed):
            after = [threading.Thread(target=chain, args=(c,)) for c in [pages, *([c] for c in side if "SB_E2E_PART=" in c)] if c]
            for t in after:
                t.start()
            for t in after:
                t.join()

    threads = [threading.Thread(target=packages), threading.Thread(target=chain, args=([c for c in side if "SB_E2E_PART=" not in c],))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for cmd, text in failed:
        print(f"check.py: FAILED: {cmd}", file=err, flush=True)
        for line in closing_lines(text):
            print(f"  {line}", file=err, flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    os.chdir(ROOT)
    with heavy_slot.slot("--list" not in sys.argv and heavy(commands(sys.argv[1:], os.environ))):
        code = main(sys.argv[1:])
    sys.exit(code)
