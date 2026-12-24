// Chat sessions (`/v1/airlie/chat/threads`, pins, the repositories a person may pin) and a stored message as the
// client's UI message. The turn itself streams through `stores/turns.ts` on the AI SDK.

import type { UIMessage } from "ai";
import { request } from "./index";
import type { EngineStatus } from "./engines";

export type ChatKind = "plain" | "repository";

/** A chat in the list (`running`: a turn is in flight; times are epoch seconds). */
export type ThreadRow = {
  id: string;
  kind: ChatKind;
  title: string;
  repo: string | null;
  base_ref: string | null;
  backend?: string | null;
  working_mode?: string | null;
  /** "airlie/chat-<12 hex>" for a repository chat. */
  branch: string | null;
  running: boolean;
  created: number;
  updated: number;
  /** A repository chat whose worktree automatic cleanup keeps. */
  worktree_pinned?: boolean;
  /** The person pinned this chat in the side nav. */
  pinned?: boolean;
};

export type Usage = { prompt_tokens: number; completion_tokens: number; cached_tokens: number; max_context: number };

export type TodoItem = { id: string; text: string; status: "pending" | "in_progress" | "done" };

export type ApprovalData = {
  id: string;
  tool: string;
  arguments: Record<string, unknown>;
  /** Only in a stored part, once answered; "failed": approved, and the call it ran failed (`error` says how). */
  answer?: "approved" | "denied" | "failed";
  error?: string;
  /** The server no longer waits on this request (serve restarted since it was asked). */
  expired?: boolean;
};

/** A part as the server stores it: the AI SDK's UI parts, plus `airlie_upload` (`{upload, name?}`) on a user message. */
export type StoredPart = { type: string; [field: string]: unknown };

export type StoredMessage = {
  id: string;
  role: "user" | "assistant";
  parts: StoredPart[];
  created: number;
  usage: Usage | null;
  interrupted: boolean;
};

export type ThreadDetail = ThreadRow & { todos: TodoItem[]; messages: StoredMessage[] };

export type ChatMeta = { usage?: Usage; interrupted?: boolean; created?: number };
/** The `data-engine` payload: the manager's row for the engine or VM the turn waits for (`engine` is its name). */
export type EngineData = { engine: string; state: EngineStatus["state"]; detail: string; progress: EngineStatus["progress"] };
/** The `data-story` payload: a /story reply as the story card's request. */
export type StoryData = { text: string };
/** A job a story card started (`/v1/airlie/stories` answered `job_id` and `kind`). */
export type StartedJob = { job_id: string; kind: string; label?: string };
/** The `data-job` payload: the job the story card `story` started, kept on its message. */
export type JobData = StartedJob & { story: string };
export type JobPart = { type: "data-job"; id: string; data: JobData };
export type ChatData = {
  approval: ApprovalData;
  convert: ConvertOffer;
  engine: EngineData;
  todos: TodoItem[];
  story: StoryData;
  job: JobData;
};
export type AirlieUIMessage = UIMessage<ChatMeta, ChatData>;

/** What the chat row's status popover shows (`GET .../status`); `since` is epoch seconds, `ahead` and `pushed` are null
 * when the session has not opened or the host's mirror cannot say. */
export type SessionStatusData = {
  /** The model id the chat runs with. */
  model: string;
  vm: { name: string; state: EngineStatus["state"]; detail: string; since: number; memory_gb: number } | null;
  /** `model` is the role's model key; `label` the name people see ("Gemma 4"). */
  engine: { name: string; model: string; label: string; state: EngineStatus["state"]; footprint_gb: number };
  memory: { used_gb: number; budget_gb: number; waiting: string | null };
  branch: { name: string; base: string; ahead: number | null; pushed: boolean | null } | null;
  /** The tools this kind of chat asks the person about before it uses them (config `chat.kinds.<kind>.ask_first`). */
  ask_first: string[];
};

const THREADS = "/v1/airlie/chat/threads";

const repoPath = (repo: string): string => repo.split("/").map(encodeURIComponent).join("/");

export function listSessions(kind?: ChatKind): Promise<ThreadRow[]> {
  return request<ThreadRow[]>(kind ? `${THREADS}?kind=${kind}` : THREADS);
}

export function createSession(
  kind: ChatKind,
  repo?: string,
  baseRef?: string,
  backend?: string,
  workingMode?: string,
): Promise<ThreadRow> {
  return request<ThreadRow>(THREADS, {
    method: "POST",
    body: { kind, repo, base_ref: baseRef, backend, working_mode: workingMode },
  });
}

export function getSession(id: string): Promise<ThreadDetail> {
  return request<ThreadDetail>(`${THREADS}/${encodeURIComponent(id)}`);
}

export function sessionStatus(id: string): Promise<SessionStatusData> {
  return request<SessionStatusData>(`${THREADS}/${encodeURIComponent(id)}/status`);
}

/** What a chat can be set to (`GET /v1/airlie/chat/options`): the models allowed now and the agents a person
 * may address with `@name`. */
export type ChatOption = { id: string; label: string };
export type ChatOptions = { models: ChatOption[]; agents: ChatOption[]; default?: string };

export function chatOptions(): Promise<ChatOptions> {
  return request<ChatOptions>("/v1/airlie/chat/options");
}

/** Change the model a chat runs with (409 while a turn runs, 400 for one not allowed). */
export function updateSession(
  id: string,
  settings: { model?: string; worktree_pinned?: boolean; pinned?: boolean },
): Promise<ThreadRow & { model: string }> {
  return request(`${THREADS}/${encodeURIComponent(id)}`, { method: "PATCH", body: settings });
}

export function deleteSession(id: string): Promise<void> {
  return request<void>(`${THREADS}/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export type ConvertOffer = {
  id: string;
  reason: string;
  repo: string | null;
  answer?: "converted" | "declined";
};

/** Answer a conversion offer. A yes turns this plain chat into a repository chat and keeps its messages. */
export function convertSession(
  id: string,
  body: { offer_id: string; repo?: string; decline?: boolean },
): Promise<ThreadDetail> {
  return request<ThreadDetail>(`${THREADS}/${encodeURIComponent(id)}/convert`, { method: "POST", body });
}

export function stopSession(id: string): Promise<void> {
  return request<void>(`${THREADS}/${encodeURIComponent(id)}/stop`, { method: "POST" });
}

/** Start the story of a story card on the board, once (the server claims the card first: a second start is 409); answers
 * the job part it kept on the card's message, so a reload shows it started. */
export function startStoryCard(id: string, story: string, body: { text: string; repo: string; workflow?: string }): Promise<JobPart> {
  return request<JobPart>(`${THREADS}/${encodeURIComponent(id)}/stories/${encodeURIComponent(story)}/start`, { method: "POST", body });
}

export async function listPins(): Promise<string[]> {
  return (await request<{ pins: string[] }>("/v1/airlie/chat/pins")).pins;
}

export function pinRepository(repo: string): Promise<void> {
  return request<void>(`/v1/airlie/chat/pins/${repoPath(repo)}`, { method: "PUT" });
}

export function unpinRepository(repo: string): Promise<void> {
  return request<void>(`/v1/airlie/chat/pins/${repoPath(repo)}`, { method: "DELETE" });
}

/** The repositories airlie knows ("owner/name"): what a person may pin. */
export async function listRepositories(): Promise<string[]> {
  return (await request<{ repos: string[] }>("/v1/airlie/repos/names")).repos;
}

/**
 * A stored message as the client's UI message: its parts stay as they are (`airlie_upload` parts too: SentFile
 * renders them), usage and interrupted go to `metadata`.
 */
export function toUIMessage(m: StoredMessage): AirlieUIMessage {
  const metadata: ChatMeta = { created: m.created };
  if (m.usage) metadata.usage = m.usage;
  if (m.interrupted) metadata.interrupted = true;
  return { id: m.id, role: m.role, parts: m.parts as unknown as AirlieUIMessage["parts"], metadata };
}
