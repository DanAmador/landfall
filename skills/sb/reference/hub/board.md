# sb hub: the board

## The board and the phone page

The hub page (`http://127.0.0.1:8765/`) is a kanban board that redraws itself every few seconds, keeping
scroll, the open panel and half-typed text. Above it: the counts, one chip per account (5-hour use, reset
time, sign-in state), one chip per project (its repo, Unity and provider widgets open in the side panel), and
filters (project, map, text) kept in the page link. Columns:

| column | holds |
|---|---|
| Needs you | open questions, sessions that need you, signed-out accounts, grilling and architecture tickets (their options as buttons, the recommended one filled, and a line for your own answer) |
| Ready | what can be queued, by project then map; the rest of the open tickets folded underneath |
| Queued | tonight's order: drag to reorder, drag back to Ready to untick (or a card's menu) |
| Running | queue workers and the sessions you run by hand ("yours"), each with its latest step |
| Done | every finished item of the last 7 days, newest first: commit, checks, self-checks, report and log |
| Failed | failed and skipped items with the reason; Tick again queues one afresh |

Dragging a Ready card into Queued queues it (and what it waits on). Dismiss and Clear quiet
sessions take rows off the board without stopping anything. A card opens a side panel: why, done when, paths,
checks, comments, its map's handoff, checkpoint and newest run board, Open in Obsidian links (`sbmap uri`), and
the actions Done, Drop, Release, Comment, Tier and the map's Checks, each confirmed and each run through
`sbmap` (`GET /api/ticket?key=`, `POST /api/ticket/<action>`); a ticket a queue worker is running refuses them,
and a failed `sbmap` shows its own message.

A worker whose change shows on screen looks at its own screenshots or short clips before it commits and
leaves them in `<run folder>/<num>-media/` (the brief's rule: png, jpg, gif, webp, mp4 or webm, at most 6,
each under 8 MB). When the item ends, done or failed, the hub records their names; its Done or Failed card
shows up to 3 thumbnails and the side panel shows all of them, videos with controls. The files come only from
`GET /api/media?key=<item>&name=<file>`, which serves a name the item recorded from that folder alone (with
byte ranges, so a phone plays the clips) and answers anything else with an empty 404.

**The run's graph.** In the Steps layout, the default, the Flow tab opens on one card per map of the run, a frame
per project: the map's name, its title, how many tickets are done of how many, how many are active (running, or
in checks, landing or review), and a bar per ticket, step by step, as tall as the minutes worked on it (one scale
for every card) and in the colour of the account that worked; a low dashed bar has not run. An arrow says a
ticket of one map waits for a ticket of another; two maps that wait for each other share one arrow with two
heads; an arrow that a longer way already says is left out. Maps no arrow touches stand below the rest. The
jobs of a project, which have no map, share a card. Pointing at a card lights its arrows and fades the rest. A
click opens the map: its tickets by steps, alone, with **All maps** to go back up. Every ticket has a title part of
one size (title, state, minutes worked, account and model) with its top on its step's line, and below it a block as
deep as the minutes worked: 42 px an hour in every map, no cap, in the account's colour, softer once the ticket is
done. One that has not run has no block and a dashed edge; one that ran with no minutes kept has a thin hatched strip.
The minutes are the note's (`run_minutes`) plus what is not on it yet (`lib/work.ts`). The legend at the bottom names
each account's colour and shows how deep an hour is; a click on an account fades the others' tickets. The open map is `fm=<map>` in
the page link, so a reload, Back and a shared link keep it; a link with an open ticket (`t=`) opens on that
ticket's map. In an opened map, a ticket that waits for tickets of other maps has a dashed tag above it ("From
Level editor"), and one they wait for has a tag below it ("To Release"), each with a short dashed arrow. With more
than one map the tag names the first and says "+2"; its hover text lists every ticket by map. A click opens that
map with the linked ticket picked. Picking a ticket lights its whole path, counted through other maps too, and
fades the other arrows and tags. An ended run in History has the same two layers. The cards are worked out in
`packages/web/src/lib/mapCards.ts`, the opened map in `nightGraphLayers.ts`. Vertical and Horizontal (Settings)
draw every ticket at once, as before.

Below 768 px the two layers are lists. First a card per map, as wide as the page, and under one that waits for
other maps "Needs Looks, Level editor" (every map it waits for, one an arrow leaves out too). A tap opens the
map's tickets by step: title, state, minutes worked, account and model, and a bar as long as the work in the
account's colour, the run's longest ticket filling the row. The tags to other maps sit above and below their
ticket and open that map; a tap on a ticket opens its sheet. Everything tapped is at least 40 px high. The
Wi-Fi phone page (below) and the Vertical setting keep one list grouped by map.
**Overview** is what the page opens on: how many of the run's tickets are queued, at work, in checks, waiting, done and
stopped (a click lights that stage's tickets), then a row per map with a stop per ticket, maps at work first. A stop opens
its ticket, the arrow beside a map lists its tickets by name, and a map whose every ticket left waits for another map says
which. It redraws with the page. A link that picks a map (`map=`), opens one in the graph (`fm=`) or filters it (`fs=`) opens on Flow.

**The top bar** has every tab: Overview, Flow, To do, Queue, Agents and History (keys 1 to 6). The first four share the head of the live run. Beside Pause is the time left ("About 2 h left, until 14:30"; a narrow bar shows only "2 h"), on every tab; a click opens the time per map and per task over the page, so nothing under it moves. It is not there while the run stops or before the tickets are read.

**Agents** (key 5) holds the accounts: who can work, both limits of each as a bar with one box for every ticket that still fits, sign-in, how many at once, on or off, the model for each size of work, how busy the last days were, and how many agents each project runs at once. Smart, Fast and Small are a menu each: Newest first, then the names of `GET /api/agents/models`; a pick posts `/api/agents/model`, and Newest posts `null`. An account whose list is empty shows the three names and why there is no menu. A dot on the tab says an account is signed out or low. A dotted underline or an (i) explains itself on hover or a tap. The phone page shows it all and changes nothing.

A queue loop that keeps failing is a red line above the head. While somebody asks for the next turn on Unity (or
another lock), a line there says who has it, who is next and for how long; it is red when the holder went past the time
it asked for.

**Phone page.** `python3 scripts/sbhub_lan.py serve` (port 8766, every interface; the `sb-hub-lan` entry in
`.claude/launch.json`) serves the same page read-only to a phone on the WiFi: `sbhub_lan.py url` prints its
address, `http://<the machine's WiFi address>:8766/v/<token>/`. The token (32 characters, `$SB_HUB_HOME/lan-token`)
is in every path; without it every path answers an empty 404. It forwards reads under `/api/` and
`POST /api/restart` to the hub. Every other write answers 403, and the page turns its other controls off.

**Restarting the hub.** The **Restart** button in Settings (on both the board and the LAN phone page)
calls `POST /api/restart {force?}`: it saves state, answers `{ok: true, items, running}`, and ends the hub
process without ending its workers (`os._exit(1)`), so the service (`com.sb.hub`) starts a new hub that adopts
running workers and keeps the queue intact. While a landing holds a repo's lock, `POST /api/restart` answers
`409 {ok: false, error: "landing in progress", landings: [...]}` unless `{force: true}` is sent; Settings
offers to wait for the landing or confirm a second time to restart anyway. Once `/api/state` answers again, the
page shows one line comparing the queue item and running worker counts before and after.

## The night on the phone

While `serve` runs the queue it keeps one note, `wayfinder/runs/hub-now.md`, in the vault: when it was written
and whether the queue is running, paused or empty; then a block per map with something running, queued or
ended today (counts, the running tickets with minutes and last step, the next ones, the ended ones with their
outcome and reason, each a wikilink); last, what waits for you. It is rewritten whole (a hidden temp file,
then a rename) on every start and end and at most every 5 minutes while something runs, and only when its
text changed apart from the time, because Obsidian Sync uploads every change and keeps old versions against
a 1 GB limit. Sync uploads only while Obsidian is open on the Mac.

## A session's thread

The panel a session opens on the board starts with its thread: what it said, what you sent it, the
questions it waits on, and a box to answer.

- **`GET /api/thread?agent=`** answers `{agent, known, entries}`, oldest first: `reply` entries
  `{id, at, text}` (the last 20, as markdown) and `message` entries `{id, at, text, delivered, lost}`
  (both null while it waits). 404 when the board does not know the session.
- The replies come from the transcript file each Claude hook event names (`transcript` on
  `POST /api/report`); the hub reads what was added to it, never the whole file again. Text between tool
  calls counts, so a running worker can be followed. `known` is false when no transcript was named:
  Codex and Antigravity sessions show none.
- The box sends with `POST /api/send`, so a message is delivered as any other: at the session's next
  step or turn.

## Quick questions

The page's box asks the hub a short question and gets a few lines back, outside the queue (ticket
335): a paused or full queue never holds it up, and the same words asked twice get two answers (a
one-off job refuses them the second time in a day).

- **`POST /api/quick`** `{words, on?: {project?, map?, ticket?}}` answers `{ok, id, state}` at
  once, `state` `working` or `waiting` (behind the quick question that runs: one at a time). Only
  the page's own box asks: a request without the hub's own `Origin` gets 403.
- **`GET /api/quick/:id`** answers `{ok, id, state, words, on, answer, account, asked, ended}`:
  `answer` is markdown once `state` is `answered`, `out_of_time` (three minutes from its start: the
  session is killed), `stopped` (the hub restarted while it was open: "Stopped, ask again.") or
  `failed`; null while it is `waiting` or `working`.
- The session (`hub_quick.py`): one `claude -p` on the everyday model (sonnet) of the Claude account
  with the most 5-hour room, the queue's own workers not counted against it; its usage readings
  update that account as a worker's do. It runs with `--tools Read Grep Glob Bash`,
  `--permission-mode dontAsk`, Bash allowed only for sbmap, Edit, Write and `git` refused, and no
  MCP server: it reads the vault (sbmap, Read) and a few lines on the queue and recent history in its
  prompt, files an idea as a ticket with `sbmap new` and names it, and never edits code, touches the
  queue or commits. The questions are kept in `<home>/quick.json` (the newest 50), each log in
  `<home>/quick/<id>.log`.
