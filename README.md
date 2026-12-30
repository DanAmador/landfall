# Landfall

**Plan work as notes in Obsidian. Coding agents build it while you're away. You wake up to finished, checked commits and a short list of what needs you.**

![Four tickets drawn as a flow: one is done, two agents work side by side on the next two, and the last waits for both](docs/media/flow.png)

*One map as a flow, with sample data. Each box is a ticket, and each ticket starts when the ones above it are done.*

Landfall is for people who already use a coding agent such as Claude Code and want it to get through
a list of work, not one chat at a time. It runs on your own machine, on **macOS or Linux**.

It is an extension of [Wayfinder](https://github.com/mattpocock/skills/tree/main/skills/engineering/wayfinder),
Matt Pocock's skill for planning big work as a map of tickets. Wayfinder charts the route.
Landfall organizes it for autonomous overnight runs, with Obsidian as the intermediary between you and
the agents.

## How it works

1. **You describe an idea.** `/landfall chart` asks you questions, then writes a *map*: a note with the
   goal, and a set of small *tickets*, each with a test for when it is done.
2. **You say go.** `/landfall tonight` shows what it would run, and you confirm once.
3. **Agents work through the queue.** Each ticket gets its own copy of the repo. The hub runs your
   checks, merges what passes into your local branch, and then has it reviewed against the ticket.
4. **You read the morning list.** `/landfall morning` says what landed, what fell short and why, and
   what only you can decide.

Everything is plain markdown in your vault, so you can read, edit or undo it without Landfall.

## Install

You need `git`, Python 3.11 or newer, [Claude Code](https://claude.com/claude-code) and an
[Obsidian](https://obsidian.md) vault. The hub also needs Node and `pnpm`.

```bash
git clone https://github.com/DanAmador/SB.git landfall
cd landfall
./install.sh
```

It stops before changing anything when `python3` (3.11 or later) or `git` is missing. `./install.sh --yes`
asks nothing and takes the recommended parts: the two agents and the hub mods.

The installer asks before each optional part. If your vault is not at `~/Documents/Second Brain`, set
its path first, and put the same line in your shell's startup file:

```bash
export SB_VAULT="$HOME/path/to/your vault"
```

Then check that it works:

```bash
landfall map maps
```

It lists your maps, so a new vault prints nothing yet. If the command isn't found, the installer has
printed the line to add to your `PATH`.

## Your first evening

1. Start the hub. It keeps running in the background, and `--no-lan` keeps it off your WiFi:

   ```bash
   landfall service install --no-lan
   ```

2. Open <http://127.0.0.1:8765>.
3. In Claude Code, inside your project, type `/landfall chart` and your idea. Start small: two or three
   tickets.
4. Type `/landfall tonight`, read the proposal and say go.
5. In the morning, type `/landfall morning`.

## What you can ask for

You can type `/landfall` and say what you want in your own words. These are the shortcuts:

| Type | To |
|---|---|
| `/landfall` | see where everything stands |
| `/landfall chart <idea>` | turn an idea into a map and tickets |
| `/landfall capture` | file loose notes and bugs as tickets |
| `/landfall run` | work through tickets while you stay |
| `/landfall tonight` | queue work for while you're away |
| `/landfall morning` | see what happened |
| `/landfall resume` | pick up after a crash or a usage limit |
| `/landfall ask <question>` | search what earlier work found out |
| `/landfall learn <source>` | save something for later agents |
| `/landfall close <map>` | finish a map and write its report |

In a terminal, `landfall map` works with maps and tickets, `landfall hub` with the queue, and
`landfall service` with the background service.

## Before you run it: what it can do on your machine

Landfall runs agents without asking you at each step. Use it on projects you trust, on a computer
only you use.

- **Agents run commands and commit.** The hub merges into your local branch.
- **Checks are not sandboxed.** Your project's check commands run with your own user's rights, on code
  an agent has just changed. How far the agents themselves are contained depends on which one you use.
- **Your code goes to your model provider.** Agents read the repo, the ticket and notes in the vault.
  The hub can use any supported agent account it finds signed in on your machine.
- **The board has no login on your own machine.** Without `--no-lan`, the service also puts a phone page
  on your WiFi over plain HTTP, behind a secret link. Leave `SB_HUB_PHONE_ADDRESS` unset
  for now: that second phone address is not ready for shared networks.

This is early software, built for one person's daily use and now shared. There is no numbered release yet.

## Good to know

- **Agents:** Claude Code is the main one. The hub can also run tickets with Codex and Antigravity.
- **Windows:** not supported as the main machine. A Windows PC can be an extra one over SSH
  ([machines](skills/sb/reference/hub/machines.md)).
- **Obsidian plugin:** ticket statuses are written in the format of the Operon plugin, so install it if
  you want its boards.
- **Stop it:** `landfall service uninstall` stops the hub and removes the background service.

## Learn more

- [How Landfall works](docs/how-it-works.md): what makes a ticket succeed, the hub in detail, every
  requirement and the folder layout.
- [The hub's reference](skills/sb/reference/hub.md).

## License

[MIT](LICENSE)
