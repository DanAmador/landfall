# sb-workflow: layout for an agent

Skills, hooks and a local hub (queue, runner, board) for running tickets from an Obsidian vault. README.md is for people.

## Folders
- `bin/landfall`: the short command on PATH: `landfall map|hub|service` runs `sbmap.py`, `sbhub.py`, `sbhub_service.sh`.
- `skills/sb/scripts/`: the Python tools: `sbmap.py` (maps and tickets), `sbqueue.py`, `sbhub.py` + `hub_*.py` (the hub core). The queue's loop is `hub_supervisor.py` and its parts, each calling only those before it: `hub_sup_base`, `_accounts`, `_landing`, `_mending`, `_bundles`, `_reviews`, `_starts`.
- `skills/sb/hub/packages/`: pnpm workspace: `contract` (zod schemas, shared types), `server`, `web` (board page, Playwright e2e).
- `skills/sb/{verbs,reference,templates,hooks}/`: slash-verb prompts, docs (`reference/contract.md`, `hub.md`, the index of `hub/`), `guard_git.py`.
- `tests/`: unittest, one `test_*.py` per area; `fixtures/` holds the tracked contract fixtures. `tools/layout.py` makes the map below.
- `agents/`, `mods/`, `output-styles/`, `obsidian/`: sub-agent prompts, Claude mods, output style, vault snippets.

## Big scripts (over 700 lines): section name first-last line
Refresh with `python3 tools/layout.py`; `tests/test_agents_page.py` fails when a name here is gone.
- hub_agents.py: AgentDriver 175-251, ClaudeDriver 252-393, AgyDriver 394-526, the counter-review 600-905
- hub_cli.py: review_hold 214-350, cmd_queue 807-1003, main 1519-1658, main.add 1531-1658
- hub_editors.py: main 395-560, a Unity stage held 962-1093, a finished ticket's Play 1094-1427, Rehearsal 1283-1413
- hub_git.py: tickets side by side 54-398, submodules 399-841, the hourly tidy of 988-1425, a landing that conflicts 1555-1796
- hub_rebuild.py: a landed change to 22-702, Rebuild 189-515, SwitchWatch 551-702, every stop of the 703-765
- hub_run.py: a commit is compiled 293-510, small words and files 651-928, one ticket from its 929-2910, TicketRun 985-2910
- hub_state.py: a stuck queue worker 552-4871, Hub 712-4812, Hub.__init__ 713-848, Hub.ticket_action 3814-3923
- hub_sup_landing.py: Landing 33-839, Landing._apply 301-451
- hub_sup_reviews.py: Reviews 49-827, Reviews._start_reviews_locked 371-510, Reviews._review_pick 511-586
- hub_sup_starts.py: Starts 49-984, Starts._start_pass 337-704, Starts._set_waits 756-905
- hub_supervisor.py: Supervisor 66-809
- hub_unity.py: the open scenes closed 40-218, the owner working in 655-967, the Unity kind 968-2349, UnityKind 990-2349
- hub_usage.py: pacing 85-920, session_usage 525-659, session_usage.four 561-659
- sbmap.py: read commands 923-1582, write commands 1780-2745, migration 3056-3665, is a ticket ready 3666-4367
- sbqueue.py: only a ready ticket 134-282, stack layers 454-949, bundles 950-1864, review_section 1147-1296

## Checks (`.sb/checks`, run in this order)
- `pnpm --dir skills/sb/hub install --frozen-lockfile`: after any change to a package.json or the lockfile.
- `pnpm --dir skills/sb/hub typecheck`, `lint`, `test`, `build`: after any change under `skills/sb/hub/`.
- `python3 tests/run_parallel.py [pattern]`: the whole Python suite, or the files named; run one file with `python3 tests/test_agents_page.py`.
- **Before you commit**: `python3 .sb/check.py`. It runs only the tests your change reaches (types, lint and quick tests for the hub's pages; the test files `REACHES` in `.sb/check.py` names for a script). A new script needs its line there, else it runs the whole suite.
- **Never run a whole suite in a ticket** (`check.py --all`, `run_parallel.py` with no file, all of Playwright): the hub runs it once, after your work lands. Only one runs at a time on this Mac; a second waits up to 10 minutes.

## Traps
- A test run changes no tracked file: a recording that differs fails and names the command that saves it, `SB_UPDATE_FIXTURES=1 python3 tests/<file>.py <Class>.<test>` (`tests/recordings.py`; refused inside a hub check). Look at the diff, then stage by name (`git add path`).
- The shell is zsh: put lists in arrays, not space-separated strings; a glob with no match is an error.
- Never restart the hub with `launchctl kickstart -k`: its SIGTERM ends the workers. Use `skills/sb/scripts/sbhub_service.sh restart`.
- Shared files that collide at landing: `sbhub.py`, `guard_git.py`, `hub_sup_landing.py`, `hub_sup_starts.py`, `README.md`. A ticket that may edit one lists it in its `paths`, so the queue runs it alone on that file.
- Edit, don't rewrite, the large scripts; the line ranges above drift, so find code by section name with grep.
- Never `git stash`, checkout/restore, `reset --hard`, switch or rebase in a shared checkout; use a throwaway worktree.
