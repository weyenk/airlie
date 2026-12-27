import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import ChatPanel from "./ChatPanel.vue";
import ConfirmDialog from "@/components/ConfirmDialog.vue";
import type { Change, FeedState } from "@/feed";
import { useFeedStore } from "@/stores/feed";
import { panelServer, thread } from "@/test-utils/chat-panel";

const feed = vi.hoisted(() => ({ opts: undefined as { onChange(c: Change): void; onState(s: FeedState): void } | undefined }));
vi.mock("@/feed", () => ({
  connectFeed: (opts: { onChange(c: Change): void; onState(s: FeedState): void }) => {
    feed.opts = opts;
    return () => {};
  },
}));

const Blank = { template: "<div />" };

function router() {
  return createRouter({ history: createMemoryHistory(), routes: [{ path: "/:rest(.*)*", component: Blank }] });
}

async function open(currentId: string | null = null) {
  setActivePinia(createPinia());
  useFeedStore().start();
  const r = router();
  confirmDialog = mount(ConfirmDialog, { attachTo: document.body });
  const w = mount(ChatPanel, { props: { currentId }, global: { plugins: [r] }, attachTo: document.body });
  await flushPromises();
  return { w, r };
}

let confirmDialog: ReturnType<typeof mount> | undefined;
afterEach(() => {
  confirmDialog?.unmount();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const button = (w: Awaited<ReturnType<typeof open>>["w"], name: string) =>
  w.findAll("button").find((b) => b.attributes("aria-label") === name || b.text() === name)!;

test("the panel offers New Chat, and Automations and Customize marked Soon", async () => {
  panelServer();
  const { w, r } = await open();
  expect(button(w, "Automations").attributes("disabled")).toBeDefined();
  expect(button(w, "Customize").attributes("disabled")).toBeDefined();
  expect(w.text()).toContain("Soon");
  await button(w, "New chat").trigger("click");
  await flushPromises();
  expect(r.currentRoute.value.fullPath).toBe("/new");
});

test("chats are grouped by pin and local time, with no repository names", async () => {
  vi.useFakeTimers({ now: new Date(2026, 11, 24, 15, 0, 0), toFake: ["Date"] });
  const day = (d: number, h = 12) => new Date(2026, 11, d, h).getTime() / 1000;
  panelServer({
    threads: [
      thread("p", { title: "pinned one", pinned: true, updated: day(1), kind: "repository", repo: "acme/api" }),
      thread("t", { title: "today one", updated: day(24) }),
      thread("y", { title: "yesterday one", updated: day(23) }),
      thread("w", { title: "week one", updated: day(20) }),
      thread("o", { title: "old one", updated: day(1) }),
    ],
  });
  const { w } = await open();
  expect(w.find('section[aria-label="Pinned"]').text()).toContain("pinned one");
  expect(w.find('section[aria-label="Today"]').text()).toContain("today one");
  expect(w.find('section[aria-label="Yesterday"]').text()).toContain("yesterday one");
  expect(w.find('section[aria-label="Last 7 Days"]').text()).toContain("week one");
  expect(w.find('section[aria-label="Older"]').text()).toContain("old one");
  expect(w.text()).not.toContain("acme/api");
  expect(w.findAll('[data-test="chat-row"]')).toHaveLength(5);
});

test("a failed load shows the error with retry", async () => {
  const server = panelServer({ threads: [thread("c1", { title: "back again" })], down: new Set(["threads"]) });
  const { w } = await open();
  expect(w.get('[role="alert"]').text()).toContain("threads are down");
  expect(w.text()).not.toContain("Loading chats");
  server.down.clear();
  await button(w, "Retry").trigger("click");
  await flushPromises();
  expect(w.find('[role="alert"]').exists()).toBe(false);
  expect(w.text()).toContain("back again");
});

test("while loading it shows no stale rows", async () => {
  setActivePinia(createPinia());
  vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
  const w = mount(ChatPanel, { props: { currentId: null }, global: { plugins: [router()] } });
  await flushPromises();
  expect(w.get('[role="status"]').text()).toBe("Loading chats");
  expect(w.find('[data-test="chat-row"]').exists()).toBe(false);
});

test("the current chat is marked current", async () => {
  panelServer({ threads: [thread("c1", { title: "one" }), thread("c2", { title: "two" })] });
  const { w } = await open("c2");
  const current = w.findAll('[aria-current="page"]');
  expect(current).toHaveLength(1);
  expect(current[0].text()).toContain("two");
});

test("picking a chat opens it", async () => {
  panelServer({ threads: [thread("c1", { title: "one" })] });
  const { w, r } = await open();
  await w.findAll("button").find((b) => b.text().startsWith("one"))!.trigger("click");
  await flushPromises();
  expect(r.currentRoute.value.fullPath).toBe("/chat/c1");
  expect(w.emitted("pick")).toEqual([["c1"]]);
});

test("a chat hint refetches the list", async () => {
  const server = panelServer({ threads: [thread("c1", { title: "one" })] });
  const { w } = await open();
  server.threads.push(thread("c2", { title: "from another device" }));
  feed.opts?.onChange({ topic: "chat", key: null });
  await flushPromises();
  expect(w.text()).toContain("from another device");
});

test("pinning a chat moves it to Pinned", async () => {
  const server = panelServer({ threads: [thread("c1", { title: "one", updated: Date.now() / 1000 })] });
  const { w } = await open();
  const row = w.get('[data-test="chat-row"]');
  await row.get('[aria-label="Chat actions"]').trigger("keydown", { key: "Enter" });
  await flushPromises();
  [...document.body.querySelectorAll<HTMLElement>('[role="menuitem"]')].find((i) => i.textContent?.trim() === "Pin chat")!.click();
  await flushPromises();
  expect(server.calls).toContainEqual({ method: "PATCH", url: "/v1/airlie/chat/threads/c1", body: { pinned: true } });
  expect(w.find('section[aria-label="Pinned"]').text()).toContain("one");
});

async function deleteChat(w: Awaited<ReturnType<typeof open>>["w"], title: string, confirm = true) {
  const row = w.findAll('[data-test="chat-row"]').find((r) => r.text().includes(title))!;
  await row.get('[aria-label="Chat actions"]').trigger("keydown", { key: "Enter" });
  await flushPromises();
  [...document.body.querySelectorAll<HTMLElement>('[role="menuitem"]')].find((i) => i.textContent?.trim() === "Delete")!.click();
  await flushPromises();
  document.body.querySelector<HTMLElement>(confirm ? "[data-confirm-ok]" : "[data-confirm-cancel]")!.click();
  await flushPromises();
}

test("deleting a chat asks in the page, deletes it and refetches the list", async () => {
  const server = panelServer({ threads: [thread("c1", { title: "one", updated: 2 }), thread("c2", { title: "two", updated: 1 })] });
  const { w } = await open();
  await deleteChat(w, "two");
  expect(server.calls).toContainEqual({ method: "DELETE", url: "/v1/airlie/chat/threads/c2", body: undefined });
  expect(w.text()).not.toContain("two");
  expect(w.text()).toContain("one");
});

test("cancelling the delete question keeps the chat", async () => {
  const server = panelServer({ threads: [thread("c1", { title: "one" })] });
  const { w } = await open();
  await deleteChat(w, "one", false);
  expect(server.calls.some((c) => c.method === "DELETE")).toBe(false);
  expect(w.text()).toContain("one");
});

test("deleting the open chat opens the next chat", async () => {
  panelServer({ threads: [thread("c1", { title: "one", updated: 2 }), thread("c2", { title: "two", updated: 1 })] });
  const { w, r } = await open("c1");
  await r.push("/chat/c1");
  await deleteChat(w, "one");
  expect(r.currentRoute.value.fullPath).toBe("/chat/c2");
});

test("deleting the only chat that is open goes to the chat start", async () => {
  panelServer({ threads: [thread("c1", { title: "one" })] });
  const { w, r } = await open("c1");
  await r.push("/chat/c1");
  await deleteChat(w, "one");
  expect(r.currentRoute.value.fullPath).toBe("/");
});

test("deleting a chat whose turn is running shows the reason and keeps the row", async () => {
  panelServer({ threads: [thread("c1", { title: "one" })], running: new Set(["c1"]) });
  const { w, r } = await open("c1");
  await r.push("/chat/c1");
  await deleteChat(w, "one");
  expect(w.get('[role="alert"]').text()).toContain("a turn is running; stop it first");
  expect(w.text()).toContain("one");
  expect(r.currentRoute.value.fullPath).toBe("/chat/c1");
});

test("the close button asks to close", async () => {
  panelServer();
  const { w } = await open();
  await button(w, "Close the panel").trigger("click");
  expect(w.emitted("close")).toHaveLength(1);
});

test("connect shows the code and the link then the account once approved", async () => {
  vi.useFakeTimers();
  const server = panelServer({ link: { pollsBeforeLinked: 1, interval: 5 } });
  const { w } = await open();
  await w.findAll("button").find((b) => b.text() === "Connect GitHub")!.trigger("click");
  await flushPromises();
  expect(w.get('[data-test="link-code"]').text()).toBe("WXYZ-0000");
  expect(w.text()).toContain("https://github.com/login/device");
  await vi.advanceTimersByTimeAsync(5000);
  await flushPromises();
  await vi.advanceTimersByTimeAsync(5000);
  await flushPromises();
  expect(w.text()).toContain("@weyenk");
  const polls = server.calls.filter((c) => c.method === "POST" && c.url.includes("/link/link-1"));
  expect(polls).toHaveLength(2);
});

test("a slow_down waits the new interval", async () => {
  vi.useFakeTimers();
  panelServer({ link: { pollsBeforeLinked: 3, interval: 5, slowAfter: 1, slowInterval: 10 } });
  const { w } = await open();
  await w.findAll("button").find((b) => b.text() === "Connect GitHub")!.trigger("click");
  await flushPromises();
  await vi.runAllTimersAsync();
  await flushPromises();
  expect(w.text()).toContain("@weyenk");
});

test("a declined code says so and offers start again", async () => {
  vi.useFakeTimers();
  panelServer({ link: { decline: true } });
  const { w } = await open();
  await w.findAll("button").find((b) => b.text() === "Connect GitHub")!.trigger("click");
  await flushPromises();
  await vi.advanceTimersByTimeAsync(5000);
  await flushPromises();
  expect(w.text()).toContain("you declined on GitHub");
  expect(w.text()).toContain("Start again");
});

test("an expired code offers start again", async () => {
  vi.useFakeTimers();
  panelServer({ link: { expire: true } });
  const { w } = await open();
  await w.findAll("button").find((b) => b.text() === "Connect GitHub")!.trigger("click");
  await flushPromises();
  await vi.advanceTimersByTimeAsync(5000);
  await flushPromises();
  expect(w.text()).toContain("the code expired: start again");
  expect(w.text()).toContain("Start again");
});

test("a link lost to a restart offers start again", async () => {
  vi.useFakeTimers();
  panelServer({ link: { gone: true } });
  const { w } = await open();
  await w.findAll("button").find((b) => b.text() === "Connect GitHub")!.trigger("click");
  await flushPromises();
  await vi.advanceTimersByTimeAsync(5000);
  await flushPromises();
  expect(w.text()).toContain("The code is gone: start again");
  expect(w.find('[role="alert"]').exists()).toBe(false);
});

test("coming back to the page polls at once", async () => {
  vi.useFakeTimers();
  const server = panelServer({ link: { pollsBeforeLinked: 2, interval: 60 } });
  const { w } = await open();
  await w.findAll("button").find((b) => b.text() === "Connect GitHub")!.trigger("click");
  await flushPromises();
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
  document.dispatchEvent(new Event("visibilitychange"));
  await vi.advanceTimersByTimeAsync(1000);
  const pollsBefore = server.calls.filter((c) => c.url.includes("/link/link-1")).length;
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  document.dispatchEvent(new Event("visibilitychange"));
  await flushPromises();
  const pollsAfter = server.calls.filter((c) => c.url.includes("/link/link-1")).length;
  expect(pollsAfter).toBeGreaterThan(pollsBefore);
});

test("a source error shows its line", async () => {
  panelServer({ linked: true, login: "weyenk", sourceError: "GitHub is slow right now" });
  const { w } = await open();
  expect(w.text()).toContain("GitHub is slow right now");
});

test("disconnect github returns to connect", async () => {
  const server = panelServer({ linked: true, login: "weyenk" });
  const { w } = await open();
  await w.findAll("button").find((b) => b.text().includes("Disconnect GitHub"))!.trigger("click");
  await flushPromises();
  expect(server.calls.some((c) => c.method === "DELETE" && c.url.includes("/link"))).toBe(true);
  expect(w.text()).toContain("Connect GitHub");
});

test("the chat list has no Mac pairing controls", async () => {
  panelServer();
  const { w } = await open();
  expect(w.text()).not.toContain("Pair a Mac");
  expect(w.text()).not.toContain("Link Telegram");
});

test("github connect sits in the footer", async () => {
  panelServer({ threads: [thread("p1", { title: "plain one", updated: Date.now() / 1000 })] });
  const { w } = await open();
  const html = w.html();
  const footer = w.get('[data-test="github-footer"]');
  expect(footer.text()).toContain("Connect GitHub");
  expect(html.indexOf("plain one")).toBeLessThan(html.indexOf('data-test="github-footer"'));
});
