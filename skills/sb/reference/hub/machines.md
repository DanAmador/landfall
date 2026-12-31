# sb hub: other computers

One hub, one queue, one vault. A project can have its tickets built on another computer on the network; the hub starts
the worker there over SSH and brings its work back. The landing and review's code reading stay on the hub's computer. Reviews prefer another editor for Play commands.

**On the page**: Agents, under Projects and Devices. It connects a computer by its address (`you@laptop.local`), looks at it
over SSH (`hub_devices.py`: does it answer, does it take this computer's key, are Python, git and Claude there, which
accounts is Claude signed in to), shows the one command that is missing, and picks which computer each project runs on.
The accounts are found by themselves. A look is made while the Agents view is open, at most every 5 minutes, or by its check button.
The phone page shows the same and changes nothing. `GET /api/devices`; `POST /api/devices/add {host}`, `remove {name}`,
`check {name}`, `switch {name, on}`, `home {repo, name|null}`, each answering the whole list. The same from a terminal:

```
sbhub.py machines                                             each computer, whether it answers, its projects
sbhub.py machines set sovereign --host me@sovereign.local --accounts personal
sbhub.py machines login sovereign spare                       the one line to run there to sign in to another account
sbhub.py machines home ~/Code/camino sovereign                its tickets run there from now on (`here`: back)
sbhub.py machines first ~/Code/camino sovereign               its tickets start there when it can take them, else here
sbhub.py machines off sovereign                               nothing new starts there (`on`: back)
sbhub.py machines remove sovereign                            off the list; its projects run here again
sbhub.py machines editor sovereign ~/Code/camino [commit]     bring the fixed editor folder there to a commit (default: main)
```

It writes `$SB_HUB_HOME/machines.json`; the hub reads a change by itself.

**Switched off** (the switch on its line): nothing new starts there, the hub does not contact it, and its projects run
here until it is on again; they stay its own. What runs there now ends first.

**First there, else here** (`machines first`; `first` beside `repos` in `machines.json`; `machines home <repo> here` ends
both). A ticket starts there when the computer is switched on, answers, does not rest, runs fewer than 2 tickets, and one of
its accounts that the queue uses has room. Else it starts here at once, with every account; one pinned to an account not
signed in there starts here. Only when the hub knows nothing yet (just started, or no question for 5 minutes) does it wait
the seconds its first question takes. The choice is made with the account (`Supervisor._pick`) and kept on the queue item
(`machine`). A run that computer failed goes on here from its last commit, costs no try and no stop, and its next try stays
here also after a restart of the hub (`failed_on`). How many tickets of the project run at once does not change.

**What that computer needs**: an SSH server that takes this computer's key, `git`, `python` (3.8+; `--python` names
another), and a `claude` signed in on its command line (`claude auth login`; the desktop app's sign-in is its own) and
as new as this one, for auto mode. Windows, macOS or Linux; nothing of sb is installed there.

**More than one Claude account there**: each is signed in there once, in a folder of its own: one in `~/.claude`, each other
in `~/.sb-claude/<account>`. `machines login <name> <account>` changes nothing: it prints the line to run on that computer
(PowerShell on Windows, else sh; a computer no look has reached yet is asked which). Then check the device on the page: a
look finds every sign-in by its account id and writes them to `machines.json` (`accounts`; `folders`, each one's folder,
`""` for `~/.claude`; `windows`). A folder signed in to another account than its name says is named there and not used. A
run gets the folder of the account the hub picked (`CLAUDE_CONFIG_DIR`). An account signed out there takes only itself
out: a look drops it from the list until a later look finds it signed in, and one that a run finds signed out rests 1 to
10 minutes, while tickets go on there on the others. No sign-in, token or key is ever copied between computers.

**`--accounts`** are the hub's names of the accounts signed in there; by hand, the first is the one in `~/.claude`, and the
next look replaces the list with what it finds. The same account on two computers has one limit:
a second computer adds hands, not tokens. Its runs count on that account here.

**One run** (`hub_relay.py` here, `relay_worker.py` there): the ticket gets its worktree here as ever; its commit and
unsaved work go over as a git bundle, only what is missing there; the worker runs in a folder of its own under
`~/.sb-relay`, never in a checkout someone works in; its output is the ticket's log here, live. After each commit its
commits, unsaved work, report and pictures come back, and once more at the end. The git guard goes along. On Windows an administrator's SSH
session has full rights, so the worker is started without them (`taskkill` is then refused to it; other ways to end a
program work), and everything it started ends with the run.

**The vault stays here, and the worker reads it live** (`relay_vault.py`). Over there `sbmap` is a stand-in: each command
travels over the run's own connection and is answered here, so nothing is copied, synced or shared on the network, and a
note changed here is what the worker reads next. It has the reading commands (`show`, `status`, `route`, `tickets`,
`wiki show`, `wiki find`, ...), `comment` on its own ticket, and for files `vault ls`, `vault cat`, `vault grep`,
`vault get` (a picture) under `wiki/` and `wayfinder/` only, and `vault put` (a new note in its map's research folder).
Every other write is refused here, not there. A search by meaning that takes over 50 s is answered by words.

**Cut off** (its time is up, Stop, the connection): what came after its last commit stays there, and the ticket's next run
goes on from it. When the ticket's worktree here has changed since, it starts from that instead, and the worker is told
the commit that holds the rest (`refs/sb/left/` in `~/.sb-relay/repos/`).

**It waits** (a project under `repos`) while the computer does not answer (tried every minute). When a run cannot start there (the key is
refused), the computer rests 1 to 10 minutes, the queue says why, and no try is spent. When Claude there is signed out of
the run's account, only that account rests there, and here it stays signed in. A connection lost three times while one ticket ran ends that ticket as failed. Only accounts the
queue uses tonight are used there.

**Unity**: a Unity project's worker there is refused every `unity` command, as here. When an editor folder is recorded for
the project on that computer (`editors`, below), the run gets its path as `SB_EDITOR_FOLDER`, to read only.

**Not there**: the hub's tools (`sb_ask`), your live messages, sem, CodeGraph, the repo's MCP servers, a
resumed session (a second try starts afresh from the kept work). Codex and agy run only here. A project with
submodules or Git LFS is refused. A run file by another name than `N.md`, `N-progress.md` or in `N-media/`, or over 64 MB,
stays there; the log names it.

**Editor folder** (`hub_editors.py`, `sbhub.py machines editor <name> <repo> [<commit>]`): keeps one fixed checkout of a
project on another computer (by default `~/sb-editor/<repo>`, outside OneDrive; recorded per project under `editors` in
`machines.json`) so a second Unity editor can stay open on it and only re-read what changed. Reuses the relay's SSH
connection and incremental git bundle; sets `core.autocrlf=input` (files are written as the project has them, and one
with Windows line endings still counts as unchanged) and `core.longpaths=true`. A switched-off device is refused without
contacting it. A transfer cut off midway leaves the folder untouched at its previous commit.

**The folder follows `main` by itself** (`hub_editors.Copies`, a step of the hub's tick), once it is recorded, for a
trusted project with `[tool].lock` and `[elsewhere].ready`. It goes to main's newest finished commit, never to a landing
that is still checked or was taken back, and then runs `after_update` there (the game: a compile).
- When: 30 s after main last changed, so landings close together make one copy; when the computer is switched on; after a
  hub restart; and after a play left the folder at another commit. It takes the same lock and idle check as a command
  there (below), and lets a play that waits for them go first.
- It could not start (no answer, Unity busy, the folder in use): again after a minute. It began and failed: after 1 minute,
  then twice as long each time, up to 30 minutes.
- Before it moves, `before_update` saves what the tool holds unsaved into the dated folder (the game: a scene Unity shows
  as unsaved, then opened again from disk). When that cannot be done now (Unity plays), nothing moves.
- From the first change until `after_update` is through, `<folder>.sb-editor-unusable` lies beside the folder. Cut off or
  over its time limit (5 minutes for each command, 10 for the transfer), the file stays and nothing plays there; the next
  copy repairs the folder. So does `machines editor`: it runs the project's `ready` first, and a project without one is
  repaired at once. Do not delete that file by hand.
- `after_update` ended with 1: that version does not build there. The compiler's lines are kept with the commit, plays of
  that commit answer with them, and the next commit is tried. Any other failure counts as cut off.
- `GET /api/devices` has `copies` for each device: `commit`, `at`, `usable`, `why`, `errors`, `copying`, `kept`. The record
  is `editor-copies.json` in the hub home; deleting it costs one more copy.
- Moved by hand with `machines editor`, the folder gets one copy after it, for the `after_update` that command does not run.

**You may work in that folder too.** Before it moves to another commit:
- Your edits go to `edits.patch`, and new files Git does not know to `new/<their path>`, in one dated folder beside the
  copy: `<folder>-kept-<date>`. A file that differs only in line endings is no edit. What an earlier such folder already
  holds is not kept again; the answer names that folder. Delete these folders when you no longer need them.
- Files Git ignores (Unity's `Library`) and those matching the project file's `[elsewhere].leave` stay, unless the commit
  has a file in their place: then they are set aside too. A left file that belongs to one set aside (`a.cs.meta` to
  `a.cs`) is also copied along.
- A commit that is on no branch gets the ref `refs/sb/kept/<date>`.
- Branches never move, except `main`: when it is checked out and the commit is a later one of the project's own `main`,
  it goes along. For any other commit the folder leaves the branch where it is (a detached HEAD).
- On another branch than `main`, or with a merge, rebase or bisect unfinished, the folder is in use: nothing moves and the
  answer says why. So `git switch -c my-idea` there keeps the hub's updates away until you switch back.

The command prints what was set aside, where, and the commands that bring it back; `sync` returns the same as `kept`
(`folder`, `patch`, `edits`, `new`, `again`, `ref`, `back`). New files brought back never replace a file that is there.
Not covered: edits hidden from Git with `assume-unchanged` or `skip-worktree`.

**A command in the other editor** (`hub_editors.run_elsewhere(home, name, repo, commit, args, by=..., pictures=...)`)
requires a trusted project with `[tool].lock` and `[elsewhere].ready` on main. Give it a project-relative executable and
its arguments, plus any relative picture paths to retrieve. The hub grants `<lock>@<device>` to a unique holder for
this call. On the device it checks `ready`, updates only when the commit differs, runs the configured update hooks,
verifies HEAD and file content (CRLF and LF count alike), runs the command, and waits for `ready` again. The result
has `status: played`, `commit`, `output` (combined stdout/stderr), `exit_code`, and `pictures` (base64 by relative path).
A command's nonzero exit is returned as such. Infrastructure failures return `status: not played` and a `reason`.
`wait=SECONDS` waits for the editor there when it is in use; without it that is `not played` at once.
`leave` allows extra untracked paths, and `stays_here` excludes matching requested pictures from the return.

**A finished ticket plays there first** (`hub_editors.Rehearsal`, called by the landing). Before a game ticket takes
the Mac's Unity lock, the hub plays the Play checks of its report on the first switched-on device that takes them, on
the ticket's own last commit. A check can play there when its `Command` is one plain command of a file in the project
(no `&&`, `$` or path outside it but a probe in the ticket's run folder, which is sent along), it has a `Prints` line, and it names no kind in `stays_here`. It passes on exit 0
with the `Prints` text in the output; the Mac then leaves it out, and with nothing left it only compiles, with no agent.
Checks that share one command play once. On exit 1, or
without that text, it plays there again on the main the ticket started from:
- it passes on main: the ticket goes back to its worker with both outputs, and takes no turn on the Mac;
- it fails on main too: that device cannot judge it, and the Mac plays it.

Any other end (off, busy, silent, another exit code) leaves the check to the Mac. So does main having changed, since
the ticket started, a file the ticket changes: then nothing is played there. A bundle plays wholly on the Mac. What was
found is kept in the run folder (`<num>-elsewhere.json`) and used again while the ticket's work stays the same.

A dropped connection keeps its reservation in `editor-reservations/` in the hub home. The device also holds an OS
file lock beside its checkout while the remote process runs. The hub retries the idle probe after a restart and
releases the reservation only when the process has let go and `ready` succeeds. Switched-off devices are left alone.

**Reviews play there first.** The hub adds a review id to its usual `sbhub.py hold` prefix. The first available editor
is remembered for that review. The hold can send named probe files and return pictures to their original paths.
Use `--check` for the In Play line, `--prints` for its expected output, and repeat `--picture` before the command's
`--` separator for its evidence. A failed remote command is repeated on the Mac; the Mac's result counts. For evidence that fails despite a zero exit code, the reviewer repeats with `--mac`. Finished
tickets already waiting for the remote editor go first. Checks listed in `elsewhere.stays_here` use the Mac.

**The Unity stage runs there when the Mac's Editor is closed or busy.** When a landed ticket's Unity stage starts and
this Mac's Editor is not open (or stays busy past `MAC_BUSY_LIMIT`), the hub takes the turn of the first switched-on
computer whose Unity is free for the whole stage (`hub_editors.take_stage`), moves its copy to the landed commit first
so `Copies` does not move it back in between, and runs the integrator against that computer (`sbhub.py editor-run` to
run a command there, `sbhub.py editor-fetch` to bring files back). After-landing check lines run on that same computer
and commit; an exit 75 alone keeps a `works` landing instead of backing it out. Checks matching `elsewhere.stays_here`
still wait for this Mac while the ticket stays landed and its other checks play there. When no Editor is free anywhere,
the ticket stays landed and waits to try again. The report and the board record which computer it played on.

`GET /api/devices` includes `editors` when editors are configured, with the project, device (null for the Mac),
state (`free`, `in use`, or `not answering`) and current lock holder in `by`.
