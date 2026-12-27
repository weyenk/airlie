import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import NewChatScreen from "./NewChatScreen.vue";
import { panelServer } from "@/test-utils/chat-panel";
import { streamResponse, textChunks, turnChunks } from "@/test-utils/ui-stream";

const Blank = { template: "<div />" };

function extend(server: ReturnType<typeof panelServer>, opts: { refuseCreate?: boolean } = {}) {
  const inner = globalThis.fetch as typeof fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, req?: RequestInit) => {
      const method = req?.method ?? "GET";
      const body = typeof req?.body === "string" ? JSON.parse(req.body) : undefined;
      if (url === "/v1/airlie/chat/locations") {
        server.calls.push({ method, url, body });
        return Response.json({
          default: "tart",
          locations: [
            { id: "tart", name: "airlie", type: "tart", status: "available", reason: null },
            {
              id: "mac",
              name: "Studio Mac",
              type: "mac",
              status: "online",
              reason: null,
              repos: [{ name: "local/notes", branch: "main" }],
            },
          ],
        });
      }
      if (url.startsWith("/v1/airlie/chat/repos/") && url.endsWith("/branches")) {
        server.calls.push({ method, url, body });
        return Response.json({ branches: ["main", "dev"], default: "main" });
      }
      if (opts.refuseCreate && method === "POST" && url === "/v1/airlie/chat/threads") {
        server.calls.push({ method, url, body });
        return Response.json({ detail: "no VM is free" }, { status: 409 });
      }
      if (url.startsWith("/v1/airlie/chat/threads/") && method === "GET") {
        const id = decodeURIComponent(url.slice("/v1/airlie/chat/threads/".length));
        const row = server.threads.find((t) => t.id === id);
        if (!row) return Response.json({ detail: "no such thread" }, { status: 404 });
        return Response.json({ ...row, todos: [], messages: [] });
      }
      if (url === "/v1/airlie/chat/turn") {
        server.calls.push({ method, url, body });
        return streamResponse(turnChunks("a1", textChunks("t1", "An answer.")));
      }
      if (url === "/v1/airlie/chat/attachments") {
        return Response.json({ max_per_message: 10, max_image_mb: 20, max_video_mb: 100, max_file_mb: 25 });
      }
      if (url === "/v1/airlie/chat/options") {
        return Response.json({ models: [{ id: "gemma4", label: "Gemma 4" }], agents: [], default: "gemma4" });
      }
      if (url === "/v1/airlie/chat/skills") {
        return Response.json({ skills: [{ name: "story", summary: "Start a story", action: "story" }] });
      }
      if (url.startsWith("/v1/airlie/chat/threads/") && method === "PATCH") {
        server.calls.push({ method, url, body });
        const id = decodeURIComponent(url.slice("/v1/airlie/chat/threads/".length));
        const row = server.threads.find((t) => t.id === id);
        if (!row) return Response.json({ detail: "no such thread" }, { status: 404 });
        return Response.json({ ...row, model: body?.model ?? "gemma4" });
      }
      return inner(url, req);
    }),
  );
}

async function open(opts: { refuseCreate?: boolean } = {}) {
  setActivePinia(createPinia());
  const server = panelServer({
    linked: true,
    login: "weyenk",
    githubRepos: [{ repo: "acme/api", private: true, push: true, url: "" }],
  });
  extend(server, opts);
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/new", component: NewChatScreen },
      { path: "/:rest(.*)*", component: Blank },
    ],
  });
  await router.push("/new");
  const w = mount(NewChatScreen, { global: { plugins: [router] }, attachTo: document.body });
  await flushPromises();
  return { w, router, server };
}

afterEach(() => {
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
  Reflect.deleteProperty(document, "startViewTransition");
});

test("opening the new-chat screen creates nothing", async () => {
  const { w, server } = await open();
  expect(server.calls.some((c) => c.method === "POST" && c.url === "/v1/airlie/chat/threads")).toBe(false);
  expect(w.text()).not.toContain("Connect GitHub");
  expect(w.text()).not.toContain("Pin a local checkout");
  expect(w.get('[aria-label="Model"]').text()).toContain("Gemma 4");
  expect(w.find("h1").exists()).toBe(false);
  expect(w.find('[aria-label="Search repositories"]').exists()).toBe(false);
  await w.get('[aria-label="Repository"]').trigger("click");
  expect(w.get('[aria-label="Repositories"]').text()).toContain("local/notes");
});

async function pickRepo(w: Awaited<ReturnType<typeof open>>["w"], name: string) {
  await w.get('[aria-label="Repository"]').trigger("click");
  const option = w.findAll('[role="option"]').find((row) => row.text() === name);
  await option!.trigger("click");
}

test("no repo hides branch and location, and the first message makes a plain chat", async () => {
  const { w, router, server } = await open();
  expect(w.find('[aria-label="Branch"]').exists()).toBe(false);
  expect(w.find('[aria-label="Location"]').exists()).toBe(false);
  await w.get('[aria-label="Message"]').setValue("hello");
  await w.get("form").trigger("submit");
  await flushPromises();
  expect(server.calls).toContainEqual({ method: "POST", url: "/v1/airlie/chat/threads", body: { kind: "plain" } });
  expect(server.calls).toContainEqual({
    method: "PATCH",
    url: "/v1/airlie/chat/threads/new-1",
    body: { model: "gemma4" },
  });
  expect(router.currentRoute.value.fullPath).toBe("/chat/new-1");
});

test("choosing a repository shows its default branch and location", async () => {
  const { w } = await open();
  await pickRepo(w, "acme/api");
  await flushPromises();
  expect(w.get('[aria-label="Branch"]').text()).toBe("main");
  expect((w.get('[aria-label="Location"]').element as HTMLSelectElement).value).toBe("tart");
  expect(w.get('[aria-label="Location"]').text()).toContain("airlie");
  expect(w.get('[aria-label="Location"]').text()).not.toContain("VM");
  expect(w.get('[aria-label="Location"]').text()).toContain("Studio Mac");
  await w.get('[aria-label="Branch"]').trigger("click");
  expect(w.get('[aria-label="Git mode"]').text()).toContain("Worktree");
  expect(w.get('[aria-label="Git mode"]').get('[aria-selected="true"]').text()).toContain("Worktree");
  expect((w.get('[aria-label="Git mode"]').findAll('[role="option"]').find((row) => row.text().includes("Current branch"))!.element as HTMLButtonElement).disabled).toBe(true);
});

test("a checkout on a paired device runs there", async () => {
  const { w } = await open();
  await pickRepo(w, "local/notes");
  await flushPromises();
  expect(w.get('[aria-label="Branch"]').text()).toBe("main");
  expect((w.get('[aria-label="Location"]').element as HTMLSelectElement).value).toBe("mac");
  await w.get('[aria-label="Branch"]').trigger("click");
  expect((w.get('[aria-label="Git mode"]').findAll('[role="option"]').find((row) => row.text().includes("Current branch"))!.element as HTMLButtonElement).disabled).toBe(false);
});

test("a slash opens the command menu", async () => {
  const { w } = await open();
  await w.get('[aria-label="Message"]').setValue("/");
  await flushPromises();
  expect(w.get("[data-test=slash-menu]").text()).toContain("/story");
});

test("Enter sends, and Shift+Enter leaves the message in the box", async () => {
  const { w, server } = await open();
  const box = w.get('[aria-label="Message"]');
  await box.setValue("hello");
  await box.trigger("keydown", { key: "Enter", shiftKey: true });
  await flushPromises();
  expect(server.calls.some((c) => c.method === "POST" && c.url === "/v1/airlie/chat/threads")).toBe(false);
  await box.trigger("keydown", { key: "Enter" });
  await flushPromises();
  expect(server.calls).toContainEqual({ method: "POST", url: "/v1/airlie/chat/threads", body: { kind: "plain" } });
});

test("the first message opens the chat through a view transition when the browser has one", async () => {
  const { w, router } = await open();
  const transitions: (() => Promise<void>)[] = [];
  Object.defineProperty(document, "startViewTransition", {
    configurable: true,
    value: vi.fn((cb: () => Promise<void>) => {
      transitions.push(cb);
      void cb();
      return { finished: Promise.resolve() };
    }),
  });
  await w.get('[aria-label="Message"]').setValue("hello");
  await w.get("form").trigger("submit");
  await flushPromises();
  expect(transitions).toHaveLength(1); // the navigation ran inside a view transition
  expect(router.currentRoute.value.fullPath).toBe("/chat/new-1");
});

test("a failed create keeps the message", async () => {
  const { w, router } = await open({ refuseCreate: true });
  await w.get('[aria-label="Message"]').setValue("keep me");
  await w.get("form").trigger("submit");
  await flushPromises();
  expect((w.get('[aria-label="Message"]').element as HTMLTextAreaElement).value).toBe("keep me");
  expect(w.get('[role="alert"]').text()).toContain("no VM is free");
  expect(router.currentRoute.value.fullPath).toBe("/new");
});
