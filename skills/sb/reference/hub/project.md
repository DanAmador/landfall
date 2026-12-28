# sb hub: the project file

A project describes its shared tool in `.sb/project.toml`. Run `sbhub.py project check <folder>` to read it. The command
prints the understood values as JSON, or prints the file, line and mistake and exits 1. It can run with the hub stopped.
`hub_project.load_project(repo)` reads the file from the local `refs/heads/main` commit. It returns a typed `Project`,
`None` when there is no committed file, or raises `ProjectError`. Changes in a ticket worktree or unsaved edits in the
main folder do not count. A broken file holds that project's queued tickets until the commit on main is fixed.

## Names in version 1

`version = 1` is required. All other fields are optional. A missing field is absent from the returned dictionary.
An unknown name at any depth is an error. Tables must be tables, names and paths nonempty strings, lists arrays of
nonempty strings, and turn durations positive integer minutes.

| Table | Name | Value |
| --- | --- | --- |
| `tool` | `name` | Tool's display name |
| `tool` | `lock` | Shared lock key, e.g. `unity:sk4te` |
| `tool` | `reads` | Paths whose changes need a turn |
| `tool.run` | `ready` | May the hub use the tool now? |
| `tool.run` | `busy` | Is the owner using it? |
| `tool.run` | `before_git`, `after_git` | Commands before and after a Git write |
| `tool.run` | `restart` | Restart the tool |
| `turn` | `minutes`, `each`, `long` | First ticket's turn, each further bundle member's turn, long turn |
| `texts` | `worker`, `turn`, `review` | Files to add to agent briefs |
| `elsewhere` | `shell` | Shell on another computer. `git-bash` uses Git for Windows’ `bin/bash.exe` beside the Git installation on PATH, or `bash` on POSIX. |
| `elsewhere` | `ready`, `before_update`, `after_update` | Commands before using or updating that computer's tool |
| `elsewhere` | `leave` | Patterns for new files made by the tool |
| `elsewhere` | `stays_here` | Names of evidence kept on that computer |

Command and text fields name files relative to the project. Commands are executable files, run without a shell in the
project folder. `hub_project.run_project_command(repo, command, home, timeout=120)` checks the same trusted-project
list as `sbhub.py trust` before running the executable. It returns `CommandAnswer(status, reason)` with status
`yes` for exit 0, `not now` for exit 75 or timeout, and `no` for every other exit code or a failure to start. The last
line of combined stdout and stderr is the reason. A timeout without output supplies its own reason. The timeout ends
the command and its children. The `home` argument is the hub's state folder containing `trusted`.

The remote editor runs commands through its configured shell. `before_update` receives the absolute dated backup folder as its sole argument, shared with the Git edit backup.

The queue reads the file to validate admission. Existing project kinds still answer all tool questions. The configured
lock, turns, commands and agent texts will be used by later tickets. Stored lock and state names keep their meaning.
