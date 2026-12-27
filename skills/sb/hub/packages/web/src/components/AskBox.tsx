/**
 * Home's box for plain words (ticket 336): Send gets a short answer under it from the hub's quick session; Plan this
 * opens a new Code chat in Claude with `/sb` and the words filled in, not sent. The last few questions stay.
 * The same two ways as buttons on the thing they are about (ticket 338): Explain and ChatLink.
 */
import { IconExternalLink, IconHelpCircle, IconSend } from "@tabler/icons-react";
import { useEffect, useRef, useState } from "react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { READONLY } from "@/lib/api.ts";
import { projOf } from "@/lib/board.ts";
import { ask, askQuick, clearAsked, useAsked, useQuickAnswer, type Asked } from "@/lib/hub.ts";
import { Fold } from "./bits.tsx";
import { useBoard } from "./context.tsx";
import { Markdown } from "./Markdown.tsx";

/** The link Claude's desktop app opens as a new Code chat (support.claude.com, "Open Claude Desktop with a link"):
 * `q` fills the composer without sending, `folder` asks the owner to confirm the working directory. */
export function planLink(words: string, folder: string): string {
  return `claude://code/new?q=${encodeURIComponent(`/sb ${words}`)}${folder === "" ? "" : `&folder=${encodeURIComponent(folder)}`}`;
}

/** Each project's checkout, as its tickets name it. */
const foldersOf = (tickets: readonly { readonly map: string; readonly repo?: string | undefined }[] | null): Map<string, string> =>
  new Map((tickets ?? []).flatMap((t) => (t.repo ? [[projOf(t.map), t.repo] as const] : [])));

/** A verb on the thing it belongs to: it opens a Claude chat with the `/sb` line in it, and does nothing by itself.
 * `folder`: the checkout; absent, the one the tickets of `project` name. Not on the read-only page. */
export function ChatLink({ label, words, folder, project, title }: { label: string; words: string; folder?: string | undefined; project?: string | undefined; title: string }): React.JSX.Element | null {
  const { tickets } = useBoard();
  if (READONLY) return null;
  return (
    <Button asChild size="xs" variant="outline">
      <a href={planLink(words, folder ?? foldersOf(tickets).get(project ?? "") ?? "")} title={`${title} Opens a chat in the Claude app; you send it there.`}>
        {label}
        <IconExternalLink aria-hidden />
      </a>
    </Button>
  );
}

/** The questions Explain asked while the page is open, by what they ask: a panel closed and opened again keeps its answer. */
const explained = new Map<string, string>();

/** "explain this" about one thing, through the quick path; the answer shows under the button. */
export function Explain({ what, on }: { what: string; on: { project?: string; map?: string; ticket?: string } }): React.JSX.Element | null {
  const { down } = useBoard();
  const words = `explain this: ${what}`;
  const [id, setId] = useState(() => explained.get(words));
  const [sending, setSending] = useState(false);
  const [err, setErr] = useState("");
  if (READONLY) return null;
  const send = async (): Promise<void> => {
    setSending(true);
    const out = await askQuick(words, on);
    setSending(false);
    setErr(out.ok ? "" : `Not sent: ${out.words}`);
    if (!out.ok) return;
    explained.set(words, out.id);
    setId(out.id);
  };
  return (
    <div className="flex min-w-0 flex-col items-start gap-1">
      <Button type="button" size="xs" variant="outline" disabled={down || sending} title="A short answer, here" onClick={() => void send()}>
        <IconHelpCircle aria-hidden />
        {sending ? "Asking…" : "Explain"}
      </Button>
      {err !== "" && (
        <p role="alert" className="text-sm text-destructive">
          {err}
        </p>
      )}
      {id !== undefined && (
        <div className="w-full rounded-lg border bg-card p-3 text-sm">
          <Answer key={id} a={{ id, words }} />
        </div>
      )}
    </div>
  );
}

export function AskBox(): React.JSX.Element {
  const { scope, tickets, down } = useBoard();
  const asked = useAsked();
  const [words, setWords] = useState("");
  const [picked, setPicked] = useState("");
  const [sending, setSending] = useState(false);
  const [err, setErr] = useState("");
  const folders = foldersOf(tickets);
  const project = scope.project || (folders.size === 1 ? ([...folders.keys()][0] ?? "") : folders.has(picked) ? picked : "");
  const text = words.trim();
  const send = async (): Promise<void> => {
    if (text === "" || sending || down) return;
    setSending(true);
    const out = await ask(text, { project, map: scope.map });
    setSending(false);
    setErr(out.ok ? "" : `Not sent: ${out.words}`);
    if (out.ok) setWords("");
  };
  const [newest, ...older] = asked;
  // a question just asked, here or from the search menu: bring its answer into view, as the box sits under the graph,
  // and keep it there while the page still grows (the tickets and runs can arrive after it) until the owner moves
  const box = useRef<HTMLElement>(null);
  const seen = useRef(newest?.id);
  const newestId = newest?.id;
  useEffect(() => {
    if (newestId === undefined || newestId === seen.current) return;
    seen.current = newestId;
    const show = (): void => {
      box.current?.scrollIntoView({ block: "nearest" });
    };
    show();
    const grown = new ResizeObserver(show);
    grown.observe(document.body);
    const moved = new AbortController();
    const stop = (): void => {
      grown.disconnect();
      moved.abort();
    };
    for (const act of ["wheel", "touchmove", "pointerdown", "keydown"]) window.addEventListener(act, stop, { passive: true, signal: moved.signal });
    return stop;
  }, [newestId]);
  return (
    <section ref={box} aria-label="Ask sb" data-testid="ask" className="flex flex-col gap-2 rounded-xl border bg-card px-4 py-2.5">
      <form
        className="flex flex-col gap-2 sm:flex-row sm:items-center"
        autoComplete="off"
        onSubmit={(ev) => {
          ev.preventDefault();
          void send();
        }}
      >
        <Input
          className="sm:flex-1"
          aria-label="Ask, or add an idea"
          placeholder="Ask, or add an idea"
          maxLength={2000}
          value={words}
          onChange={(ev) => {
            setWords(ev.currentTarget.value);
          }}
        />
        <div className="flex flex-wrap items-center justify-end gap-2">
          {scope.project === "" && folders.size > 1 && (
            <Select
              className="w-full sm:w-auto sm:max-w-40"
              aria-label="Project"
              value={project}
              onChange={(ev) => {
                setPicked(ev.currentTarget.value);
              }}
            >
              <option value="">Any project</option>
              {[...folders.keys()].sort().map((p) => (
                <option key={p} value={p}>
                  {p}
                </option>
              ))}
            </Select>
          )}
          <Button type="submit" size="sm" disabled={text === "" || sending || down} title="A short answer, here">
            <IconSend aria-hidden />
            Send
          </Button>
          {text === "" ? (
            <Button type="button" size="sm" variant="outline" disabled>
              Plan this
              <IconExternalLink aria-hidden />
            </Button>
          ) : (
            <Button asChild size="sm" variant="outline">
              <a href={planLink(text, folders.get(project) ?? "")} title="Opens a chat in the Claude app with your words in it; you send it there">
                Plan this
                <IconExternalLink aria-hidden />
              </a>
            </Button>
          )}
        </div>
      </form>
      {err !== "" && (
        <p role="alert" className="text-sm text-destructive">
          {err}
        </p>
      )}
      {newest !== undefined && (
        <div className="flex flex-col gap-1 border-t pt-2">
          <div className="flex items-start justify-between gap-2">
            <p className="min-w-0 text-sm font-medium break-words">{newest.words}</p>
            <Button type="button" size="xs" variant="ghost" className="shrink-0 text-muted-foreground" onClick={clearAsked}>
              Clear
            </Button>
          </div>
          <Answer key={newest.id} a={newest} />
          {older.map((a) => (
            <Fold key={a.id} className="border-t py-1" summary={<span className="min-w-0 truncate text-muted-foreground">{a.words}</span>}>
              <Answer a={a} />
            </Fold>
          ))}
        </div>
      )}
    </section>
  );
}

function Answer({ a }: { a: Asked }): React.JSX.Element {
  const q = useQuickAnswer(a.id);
  const d = q.data;
  const open = d?.state === "waiting" || d?.state === "working";
  return (
    <div data-testid="answer" aria-live="polite">
      {d === null ? (
        <p className="text-sm text-muted-foreground">The hub no longer keeps this one.</p>
      ) : d === undefined || open ? (
        <p className="text-sm text-muted-foreground">
          {q.isError ? "The hub is not answering." : d?.state === "waiting" ? "Waiting for the question before it…" : "Thinking… up to 3 minutes."}
        </p>
      ) : (
        <Markdown text={d.answer ?? ""} />
      )}
    </div>
  );
}
