import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { createSession, deleteSession, listSessions, updateSession } from "@/api/sessions";
import type { ChatKind, ThreadRow } from "@/api/sessions";
import { liveResource } from "./live";
import { useTurns } from "./turns";

export const LAST_CHAT = "airlie.chat.last";
/** The address of the thread an earlier version of the app kept in the tab (shown read-only). */
export const LEGACY = "legacy";

/** The chat this browser had open last (a convenience: never required, storage may be blocked). */
export function lastChat(): string | null {
  try {
    return localStorage.getItem(LAST_CHAT) || null;
  } catch {
    return null;
  }
}

export function rememberChat(id: string | null): void {
  try {
    if (id) localStorage.setItem(LAST_CHAT, id);
    else localStorage.removeItem(LAST_CHAT);
  } catch {
    // blocked storage: the last chat is just not remembered
  }
}

/** The chats, current through the live feed on the `chat` topic. */
export const useSessions = defineStore("sessions", () => {
  const live = liveResource("chat", listSessions);
  const rows = computed<ThreadRow[]>(() => live.data.value ?? []);
  const loaded = computed(() => live.data.value !== undefined);
  const currentId = ref<string | null>(null);

  async function create(
    kind: ChatKind,
    repo?: string,
    backend?: string,
    baseRef?: string,
    workingMode?: string,
  ): Promise<ThreadRow> {
    const row = await createSession(kind, repo, baseRef, backend, workingMode);
    await live.refresh();
    return row;
  }

  async function remove(id: string): Promise<void> {
    await deleteSession(id);
    useTurns().forget(id);
    if (lastChat() === id) rememberChat(null);
    await live.refresh();
  }

  async function pinWorktree(id: string, pinned: boolean): Promise<void> {
    await updateSession(id, { worktree_pinned: pinned });
    await live.refresh();
  }

  async function pinChat(id: string, pinned: boolean): Promise<void> {
    await updateSession(id, { pinned });
    await live.refresh();
  }

  return {
    rows,
    loaded,
    error: live.error,
    refresh: live.refresh,
    currentId,
    create,
    remove,
    pinWorktree,
    pinChat,
  };
});
