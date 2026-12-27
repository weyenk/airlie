import type { ThreadRow } from "@/api/sessions";

export type TimeGroup = "Today" | "Yesterday" | "Last 7 Days" | "Older";
export type ChatGroupName = "Pinned" | TimeGroup;

const startOfLocalDay = (ms: number): number => {
  const d = new Date(ms);
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
};

/** The time group of a chat, in the person's local calendar. Pinned chats are grouped separately. */
export function timeGroup(updated: number, nowMs: number = Date.now()): TimeGroup {
  const days = Math.round((startOfLocalDay(nowMs) - startOfLocalDay(updated * 1000)) / 86_400_000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 7) return "Last 7 Days";
  return "Older";
}

const ORDER: ChatGroupName[] = ["Pinned", "Today", "Yesterday", "Last 7 Days", "Older"];

/** Every chat once: pinned first, then the local-time groups, newest first inside each. */
export function groupChats(rows: ThreadRow[], nowMs: number = Date.now()): { name: ChatGroupName; chats: ThreadRow[] }[] {
  const buckets = new Map<ChatGroupName, ThreadRow[]>(ORDER.map((name) => [name, []]));
  const sorted = [...rows].sort((a, b) => b.updated - a.updated || b.created - a.created);
  for (const row of sorted) {
    const name = row.pinned ? "Pinned" : timeGroup(row.updated, nowMs);
    buckets.get(name)!.push(row);
  }
  return ORDER.filter((name) => buckets.get(name)!.length > 0).map((name) => ({ name, chats: buckets.get(name)! }));
}
