// Chat turns on the AI SDK: one `Chat` per session (`@ai-sdk/vue`) over `POST /v1/airlie/chat/turn`, which answers with
// the UI message stream. The store adds what the SDK does not know: a stream cut without `finish`, the engine's waiting
// line, a refused answer, the context readout, the saved thread read back after a cut, and the way back onto a turn the
// server is still running (its stream, replayed) when this page never had one.

import { Chat } from "@ai-sdk/vue";
import { DefaultChatTransport } from "ai";
import { defineStore } from "pinia";
import { reactive, watch } from "vue";
import { ApiError, authHeaders, detailOfText, signalUnauthorized } from "@/api";
import { sseEvents } from "@/api/chat";
import type { EngineStatus } from "@/api/engines";
import { getSession, stopSession, toUIMessage } from "@/api/sessions";
import type { AirlieUIMessage, EngineData, ThreadDetail, ThreadRow, TodoItem } from "@/api/sessions";
import type { SendOptions } from "./chat";
import { useFeedStore } from "./feed";

const TURN = "/v1/airlie/chat/turn";
/** Where a client that lost its stream comes back to it: the server replays the turn it is still running. */
const streamOf = (id: string): string => `/v1/airlie/chat/threads/${encodeURIComponent(id)}/stream`;
export const INTERRUPTED = "interrupted: the connection was cut before this call finished";
/** How long a refused answer's reason stays on its prompt (the buttons stay beside it). */
export const REFUSED_MS = 6000;

type Approval = { id: string; approved: boolean };

/** What the store knows of one session besides its Chat. */
type SessionState = {
  row: ThreadRow;
  /** Requests begun: a history read that began before the newest one is stale. */
  requests: number;
  loading: Promise<unknown>;
  loadError: Error | null;
  /** Whether the newest stream ended with `[DONE]` (the server finished it, by finish or by an error chunk); undefined: no stream. */
  scan: Promise<boolean> | undefined;
  stopping: boolean;
  /** The skill of the newest send: a retry resends it. */
  skill: string | undefined;
  cut: boolean;
  /** Whether the server still runs the turn, as the last history read said. */
  running: boolean;
  engine: EngineStatus | null;
  /** How much the Chat held when the engine row came: the line goes once more arrives. */
  engineAt: number;
  todos: TodoItem[];
  refused: Record<string, string>;
  /** The settle loop after a cut, while it runs (a second Reconnect joins it). */
  settling: Promise<void> | null;
};

function rowOfEngine(data: EngineData): EngineStatus {
  return {
    name: data.engine,
    kind: data.engine.startsWith("vm:") ? "vm" : "engine",
    state: data.state,
    detail: data.detail,
    progress: data.progress ?? null,
    holders: [],
    lifecycle: "",
    roles: [],
  };
}

/** A number that only grows while the newest message gets content or a message is added. */
function contentSize(chat: Chat<AirlieUIMessage>): number {
  const messages = chat.messages;
  const last = messages.at(-1);
  let size = messages.length * 1e9;
  for (const p of last?.parts ?? []) size += 1 + (typeof (p as { text?: unknown }).text === "string" ? (p as { text: string }).text.length : 0);
  return size;
}

const busy = (chat: Chat<AirlieUIMessage>): boolean => chat.status === "submitted" || chat.status === "streaming";

/** The message with every call that was still open marked as interrupted, as the server saves a stopped one. */
function interrupted(message: AirlieUIMessage): AirlieUIMessage {
  const open = new Set(["input-streaming", "input-available", "approval-requested", "approval-responded"]);
  const parts = message.parts.map((p) => {
    const part = p as { type: string; state?: string };
    if (!part.type.startsWith("tool-") || !part.state || !open.has(part.state)) return p;
    return { ...p, state: "output-error", errorText: INTERRUPTED } as typeof p;
  });
  return { ...message, parts, metadata: { ...message.metadata, interrupted: true } };
}

export const useTurns = defineStore("turns", () => {
  const chats = new Map<string, Chat<AirlieUIMessage>>();
  const sessions = reactive<Record<string, SessionState>>({});
  const feed = useFeedStore();

  /** Resolves at the next `chat` hint (they carry no key) or when the feed reconnects (changes between are not replayed). */
  function nextHint(): Promise<void> {
    return new Promise((resolve) => {
      let stop = (): void => {};
      const done = (): void => {
        off();
        stop();
        resolve();
      };
      const off = feed.on("chat", done);
      stop = watch(() => feed.generation, done);
    });
  }

  function begin(s: SessionState): void {
    s.requests += 1;
    s.scan = undefined;
    s.cut = false;
    s.stopping = false;
    s.engine = null;
  }

  /** Read the saved thread into the Chat, unless a turn has begun since the read did: its stream is the newer. */
  async function load(id: string, keepPartial = false): Promise<ThreadDetail | undefined> {
    const chat = chats.get(id);
    const s = sessions[id];
    if (!chat || !s) return undefined;
    const mark = s.requests;
    const detail = await getSession(id);
    if (s.requests === mark) s.running = detail.running;
    // `keepPartial`: the server still runs the turn this client lost, so the saved thread has not got its reply yet
    if (s.requests !== mark || busy(chat) || (keepPartial && detail.running)) return detail;
    const saved = detail.messages.map(toUIMessage);
    // The saved thread can be behind the person's newest message: the server saves it before its first
    // chunk, but a cut can land in between, or the turn may never have been accepted. Overwriting with a
    // thread that lacks it would erase the prompt; keep it — the turn's end reads again, and a Retry has
    // something to resend.
    const last = chat.messages.at(-1);
    if (last?.role === "user" && !saved.some((m) => m.id === last.id)) saved.push(last);
    chat.messages = saved;
    s.todos = detail.todos;
    return detail;
  }

  /** After a cut: read the saved thread, and while the server still runs the turn wait for its `chat` hint and read
   * again. One loop per session: a call while it runs joins it. */
  function settle(id: string): Promise<void> {
    const s = sessions[id];
    if (!s) return Promise.resolve();
    if (s.settling) return s.settling;
    const running = settleLoop(id).finally(() => {
      if (sessions[id] === s) s.settling = null;
    });
    s.settling = running;
    return running;
  }

  async function settleLoop(id: string): Promise<void> {
    for (;;) {
      let detail: ThreadDetail | undefined;
      try {
        detail = await load(id, true);
      } catch {
        return; // airlie is out of reach: the partial reply stays as it arrived
      }
      if (!detail?.running) return;
      await nextHint();
    }
  }

  async function ended(id: string, isAbort: boolean): Promise<void> {
    const chat = chats.get(id);
    const s = sessions[id];
    if (!chat || !s || isAbort || s.stopping || !s.scan) return;
    if (await s.scan) return; // the server finished the stream (an error chunk is an error, not a cut)
    s.cut = true;
    const last = chat.messages.at(-1);
    if (last?.role === "assistant") chat.messages = [...chat.messages.slice(0, -1), interrupted(last)];
    await settle(id);
  }

  function transportFor(s: SessionState): DefaultChatTransport<AirlieUIMessage> {
    return new DefaultChatTransport<AirlieUIMessage>({
      api: TURN,
      headers: () => authHeaders(),
      fetch: async (input, init) => {
        const response = await fetch(input, init);
        if (response.status === 401) signalUnauthorized();
        if (!response.ok) throw new ApiError(response.status, detailOfText(await response.text().catch(() => "")));
        if (!response.body) return response;
        const [read, passed] = response.body.tee();
        s.scan = (async () => {
          let done = false;
          let empty = true;
          try {
            for await (const event of sseEvents(read)) {
              empty = false;
              if (event === "[DONE]") done = true;
            }
          } catch {
            return done; // the connection failed: no [DONE]
          }
          // coming back (the one GET) to a turn that ended before it said a word: nothing was cut
          return done || (empty && init?.method === "GET");
        })();
        return new Response(passed, { status: response.status, headers: response.headers });
      },
      prepareSendMessagesRequest: ({ id, messages, body }) => {
        const { approvals } = (body ?? {}) as { approvals?: Approval[] };
        const skill = approvals?.length ? undefined : s.skill;
        return {
          body: {
            id,
            kind: s.row.kind,
            repo: s.row.repo ?? undefined,
            base_ref: s.row.base_ref ?? undefined,
            skill,
            approvals,
            // an answer carries no new message of the person's; a send (and a retry) only the newest one
            messages: approvals?.length ? [] : messages.slice(-1),
          },
        };
      },
      // The SDK's reconnect would ask the turn route (`<api>/<id>/stream`); what a thread's own reads answer
      // is the thread route, so send it there.
      prepareReconnectToStreamRequest: ({ id }) => ({ api: streamOf(id) }),
    });
  }

  /** The session's Chat, made once per id; its history is read from the server. */
  function chatFor(session: ThreadRow): Chat<AirlieUIMessage> {
    const known = chats.get(session.id);
    if (known) {
      sessions[session.id].row = session; // a plain chat converted to a repository chat keeps its Chat
      return known;
    }
    sessions[session.id] = {
      row: session,
      requests: 0,
      loading: Promise.resolve(),
      loadError: null,
      scan: undefined,
      stopping: false,
      skill: undefined,
      cut: false,
      running: false,
      engine: null,
      engineAt: 0,
      todos: [],
      refused: {},
      settling: null,
    };
    const s = sessions[session.id];
    const chat = new Chat<AirlieUIMessage>({
      id: session.id,
      transport: transportFor(s),
      onData: (part) => {
        if (part.type === "data-engine") {
          s.engine = rowOfEngine(part.data);
          s.engineAt = contentSize(chat);
        } else if (part.type === "data-todos") {
          s.todos = part.data as TodoItem[];
        }
      },
      onFinish: ({ isAbort }) => {
        void ended(session.id, isAbort);
      },
    });
    chats.set(session.id, chat);
    s.loading = load(session.id)
      .then((detail) => {
        // the server still runs a turn this page never saw (a reload, another tab, another device): the way
        // back onto it is its stream, not a thread that looks like it stopped
        // (unless its Chat was dropped while the read was on its way: a sign-out, a deleted chat)
        if (detail?.running && chats.get(session.id) === chat) void resume(session.id);
      })
      .catch((e: unknown) => {
        s.loadError = e instanceof Error ? e : new Error(String(e));
      });
    return chat;
  }

  function existing(id: string): { chat: Chat<AirlieUIMessage>; s: SessionState } {
    const chat = chats.get(id);
    if (!chat) throw new Error(`no chat ${id}: chatFor(session) first`);
    return { chat, s: sessions[id] };
  }

  /** Refetch the history into the Chat (only while it is not streaming). */
  async function reload(id: string): Promise<void> {
    await load(id);
  }

  async function send(id: string, opts: SendOptions): Promise<void> {
    const { chat, s } = existing(id);
    await s.loading;
    begin(s);
    s.skill = opts.skill?.name;
    const files = (opts.attachments ?? []).map((a) => ({
      type: "file" as const,
      mediaType: a.mime || "application/octet-stream",
      filename: a.name,
      url: `/v1/airlie/uploads/${a.id}`,
    }));
    await chat.sendMessage({ text: opts.sent ?? opts.text, files });
  }

  /** Stop the turn: the server cancels it and saves what it had; then the Chat stops reading. */
  async function stop(id: string): Promise<void> {
    const { chat, s } = existing(id);
    s.stopping = true; // the stream the server ends on a Stop is not a cut
    try {
      await stopSession(id);
    } finally {
      await chat.stop();
    }
    await load(id).catch(() => undefined);
  }

  /** Back onto a turn the server is still running: the stream is replayed from its start and then followed,
   * so a page that comes back reads the reply where it left off instead of a thread that looks like it
   * stopped. When the turn ended in the moment between the history read and this one there is nothing to
   * attach to (the server answers 204); the read after it finds the saved reply. */
  async function resume(id: string): Promise<void> {
    const { chat, s } = existing(id);
    begin(s);
    try {
      await chat.resumeStream();
    } catch {
      // cut again: what the server saved is read below, as after any cut
    }
    await settle(id);
  }

  /** Resend the newest message of the person's (its own id: the server keeps it once). */
  async function retry(id: string): Promise<void> {
    const { chat, s } = existing(id);
    await s.loading;
    begin(s);
    await chat.regenerate();
  }

  const refusals = new Map<string, ReturnType<typeof setTimeout>>();

  /** The server refused an answer: its reason shows beside the prompt's buttons for a while, then goes. */
  function refuse(id: string, s: SessionState, approvalId: string, reason: string): void {
    s.refused[approvalId] = reason;
    const key = `${id}\n${approvalId}`;
    clearTimeout(refusals.get(key));
    refusals.set(
      key,
      setTimeout(() => {
        refusals.delete(key);
        delete s.refused[approvalId];
      }, REFUSED_MS),
    );
  }

  /** Answer a permission prompt: no new message, the answer alone; the reply streams onto the asked message. While
   * the asking turn still streams there is nothing to answer yet (the server would refuse it): it does nothing, and
   * that stream's state is left as it is. After a cut the server still runs, a refused answer leaves the thread as
   * it was: the partial reply, the cut line, and the wait for the turn's end. */
  async function answer(id: string, approvalId: string, approved: boolean): Promise<void> {
    const { chat, s } = existing(id);
    if (busy(chat)) return;
    const wasCut = s.cut;
    const before = JSON.parse(JSON.stringify(chat.messages)) as AirlieUIMessage[]; // the SDK marks the call in place
    begin(s);
    delete s.refused[approvalId];
    await chat.addToolApprovalResponse({ id: approvalId, approved });
    await chat.sendMessage(undefined, { body: { approvals: [{ id: approvalId, approved }] satisfies Approval[] } });
    if (chat.status === "error" && chat.error instanceof ApiError && chat.error.status === 409) {
      refuse(id, s, approvalId, chat.error.message);
      if (wasCut) {
        chat.messages = before;
        s.cut = true;
        void settle(id);
        return;
      }
      await load(id).catch(() => undefined); // the saved thread says whether the prompt still waits
    }
  }

  /** A part the server saved on a message (a started story's job): shown at once, as a reload would show it. */
  function addPart(id: string, messageId: string, part: { type: string; id?: string; data: unknown }): void {
    const chat = chats.get(id);
    if (!chat) return;
    chat.messages = chat.messages.map((m) =>
      m.id === messageId ? { ...m, parts: [...m.parts, part as unknown as AirlieUIMessage["parts"][number]] } : m,
    );
  }

  /** Drop a session's Chat and state (it was deleted, or the person signed out). */
  function forget(id: string): void {
    const chat = chats.get(id);
    chats.delete(id);
    delete sessions[id];
    if (chat) void chat.dispose().catch(() => undefined);
  }

  const status = (id: string): "ready" | "submitted" | "streaming" | "error" => chats.get(id)?.status ?? "ready";

  /** The saved thread ends in a missing or an interrupted reply: a Retry has something to resend. */
  function canRetry(id: string): boolean {
    const last = chats.get(id)?.messages.at(-1);
    if (!last) return false;
    return last.role === "user" || last.metadata?.interrupted === true;
  }

  function waiting(id: string): EngineStatus | null {
    const chat = chats.get(id);
    const s = sessions[id];
    if (!chat || !s?.engine || !busy(chat)) return null;
    return contentSize(chat) > s.engineAt ? null : s.engine;
  }

  function usage(id: string): { used: number; limit: number } | null {
    const messages = chats.get(id)?.messages ?? [];
    for (let i = messages.length - 1; i >= 0; i--) {
      const u = messages[i].metadata?.usage;
      if (u) return { used: u.prompt_tokens + u.completion_tokens, limit: u.max_context };
    }
    return null;
  }

  return {
    chatFor,
    forget,
    /** Forget every session (sign-out: nothing of one person stays for the next). */
    reset: (): void => {
      for (const id of [...chats.keys()]) forget(id);
    },
    reload,
    /** The session's messages, without making its Chat (empty until `chatFor` has). */
    messagesOf: (id: string): AirlieUIMessage[] => (sessions[id] ? (chats.get(id)?.messages ?? []) : []),
    /** The session's chat row, once `chatFor` has made its Chat. */
    rowOf: (id: string): ThreadRow | null => sessions[id]?.row ?? null,
    addPart,
    send,
    stop,
    retry,
    answer,
    status,
    canRetry,
    waiting,
    usage,
    /** The turn's last cut: the stream ended without `finish` and not by Stop. */
    cut: (id: string): boolean => sessions[id]?.cut ?? false,
    /** The server still runs the turn (the last history read said so). */
    running: (id: string): boolean => sessions[id]?.running ?? false,
    /** After a cut: read the saved thread, and while the server still runs the turn wait for it and read again. */
    reconnect: settle,
    /** A Reconnect's wait for the saved reply is running. */
    settling: (id: string): boolean => !!sessions[id]?.settling,
    /** The answer to an answer that the server refused (409), shown on the prompt. */
    refused: (id: string, approvalId: string): string | null => sessions[id]?.refused[approvalId] ?? null,
    todos: (id: string): TodoItem[] => sessions[id]?.todos ?? [],
    error: (id: string): Error | undefined => chats.get(id)?.error,
    loadError: (id: string): Error | null => sessions[id]?.loadError ?? null,
  };
});
