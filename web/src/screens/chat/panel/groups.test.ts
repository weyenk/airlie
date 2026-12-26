import { groupChats, timeGroup } from "./groups";
import { thread } from "@/test-utils/chat-panel";

const at = (iso: string): number => Date.parse(iso) / 1000;

test("a chat belongs to one local-time group, including across midnight", () => {
  const now = Date.parse("2026-03-09T00:30:00");
  expect(timeGroup(at("2026-03-09T00:05:00"), now)).toBe("Today");
  expect(timeGroup(at("2026-03-08T23:50:00"), now)).toBe("Yesterday");
  expect(timeGroup(at("2026-03-03T12:00:00"), now)).toBe("Last 7 Days");
  expect(timeGroup(at("2026-03-01T12:00:00"), now)).toBe("Older");
});

test("daylight saving does not move a chat into the wrong group", () => {
  // US spring-forward: 2026-03-08 02:00 becomes 03:00. Calendar days still decide the group.
  const now = Date.parse("2026-03-09T12:00:00");
  expect(timeGroup(at("2026-03-08T01:30:00"), now)).toBe("Yesterday");
  expect(timeGroup(at("2026-03-08T03:30:00"), now)).toBe("Yesterday");
});

test("every chat appears in exactly one group", () => {
  const now = Date.parse("2026-12-24T15:00:00");
  const rows = [
    thread("a", { updated: at("2026-12-24T10:00:00"), pinned: true }),
    thread("b", { updated: at("2026-12-24T09:00:00") }),
    thread("c", { updated: at("2026-12-23T09:00:00") }),
    thread("d", { updated: at("2026-12-20T09:00:00") }),
    thread("e", { updated: at("2026-12-01T09:00:00") }),
  ];
  const groups = groupChats(rows, now);
  const ids = groups.flatMap((g) => g.chats.map((c) => c.id));
  expect(ids.sort()).toEqual(["a", "b", "c", "d", "e"]);
  expect(new Set(ids).size).toBe(ids.length);
  expect(groups.find((g) => g.name === "Pinned")?.chats.map((c) => c.id)).toEqual(["a"]);
});
