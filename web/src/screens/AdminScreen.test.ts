import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { ApiError } from "@/api";
import type { User } from "@/api/auth";
import { answerConfirm, confirmState } from "@/composables/useConfirm";
import { useBootstrapStore } from "@/stores/bootstrap";
import { useSessionStore } from "@/stores/session";
import AdminScreen from "./AdminScreen.vue";

const api = vi.hoisted(() => ({ listUsers: vi.fn(), createInvite: vi.fn(), inviteAgain: vi.fn(), deleteUser: vi.fn() }));
vi.mock("@/api/auth", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/api/auth")>()), ...api }));

const engineApi = vi.hoisted(() => ({ listEngines: vi.fn() }));
vi.mock("@/api/engines", () => engineApi);

const modelApi = vi.hoisted(() => ({ listModels: vi.fn(), setModelAllowed: vi.fn() }));
vi.mock("@/api/models", () => modelApi);

const NOW = 1_800_000_000;
const NOAH: User = { id: "u1", name: "Noah", login: "noah@github", role: "admin", created_at: NOW - 30 * 86400, credentials: 2 };
const JESS: User = { id: "u2", name: "Jess", login: null, role: "member", created_at: NOW - 20 * 86400, credentials: 1 };
const MARCUS: User = { id: "u3", name: "Marcus", login: "marcus@github", role: "member", created_at: NOW - 2 * 3600, credentials: 0 };
const ASHLEY: User = { id: "u4", name: "Ashley", login: null, role: "member", created_at: NOW - 3600, credentials: 0, has_password: true };

async function open(users: User[] = [NOAH, JESS, MARCUS]) {
  api.listUsers.mockResolvedValue(users);
  useSessionStore().me = { user_id: "u1", name: "Noah", role: "admin", via: "session" };
  const w = mount(AdminScreen, { attachTo: document.body });
  await flushPromises();
  return w;
}
type Wrapper = Awaited<ReturnType<typeof open>>;
const row = (w: Wrapper, name: string) => w.get(`[data-person="${name}"]`);
const clickButton = async (scope: { findAll(s: string): { text(): string; trigger(e: string): Promise<void> }[] }, label: string) => {
  const b = scope.findAll("button").find((x) => x.text() === label);
  if (!b) throw new Error(`no ${label} button`);
  await b.trigger("click");
  await flushPromises();
};

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW * 1000);
  setActivePinia(createPinia());
  for (const f of Object.values(api)) f.mockReset();
  engineApi.listEngines.mockReset().mockResolvedValue([]);
  modelApi.listModels.mockReset().mockResolvedValue([]);
  modelApi.setModelAllowed.mockReset().mockResolvedValue(undefined);
  api.createInvite.mockResolvedValue({ url: "/join/tok123", expires_at: NOW + 86400, user: { ...MARCUS, credentials: undefined } });
  api.inviteAgain.mockResolvedValue({ url: "/join/again", expires_at: NOW + 86400, user: JESS });
  api.deleteUser.mockResolvedValue(undefined);
  answerConfirm(false);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

test("each person shows role, passkeys, since when, Tailscale login and whether an invite waits", async () => {
  const w = await open();
  expect(w.get("[data-count]").text()).toBe("3");
  const noah = row(w, "Noah").text();
  expect(noah).toContain("you");
  expect(noah).toContain("admin");
  expect(noah).toContain("2 passkeys");
  expect(noah).toContain("noah@github");
  expect(noah).toMatch(/since [A-Z][a-z]{2} \d+/);
  expect(row(w, "Jess").text()).toContain("1 passkey");
  expect(row(w, "Jess").text()).toContain("member");
  expect(row(w, "Jess").text()).not.toContain("invite waiting");
  const marcus = row(w, "Marcus").text();
  expect(marcus).toContain("invite waiting");
  expect(marcus).toContain("invited 2 h ago");
  expect(marcus).toContain("marcus@github");
});

test("someone who joined with email and password reads as joined, not as an invite waiting", async () => {
  const w = await open([NOAH, ASHLEY]);
  const ashley = row(w, "Ashley").text();
  expect(ashley).toContain("joined");
  expect(ashley).toContain("password");
  expect(ashley).not.toContain("invite waiting");
});

test("you cannot revoke yourself; everyone else can be revoked or given a new link", async () => {
  const w = await open();
  expect(row(w, "Noah").findAll("button").map((b) => b.text())).toEqual(["New link"]);
  expect(row(w, "Jess").findAll("button").map((b) => b.text())).toEqual(["New link", "Revoke"]);
});

test("names and logins are text, never markup", async () => {
  const w = await open([{ ...NOAH, name: "<img src=x onerror=alert(1)>", login: "<b>x</b>" }]);
  expect(w.find("img").exists()).toBe(false);
  expect(w.find("b").exists()).toBe(false);
  expect(w.text()).toContain("<img src=x onerror=alert(1)>");
  expect(w.text()).toContain("<b>x</b>");
});

test("a member is told only admins can see who is here", async () => {
  api.listUsers.mockRejectedValue(new ApiError(403, "admins only"));
  useSessionStore().me = { name: "Jess", role: "member", via: "session" };
  const w = mount(AdminScreen, { attachTo: document.body });
  await flushPromises();
  expect(w.text()).toContain("Only admins can see who's here.");
  expect(w.find("form").exists()).toBe(false);
});

test("a member sees no Engines section", async () => {
  api.listUsers.mockRejectedValue(new ApiError(403, "admins only"));
  engineApi.listEngines.mockResolvedValue([{ kind: "engine", detail: "", progress: null, holders: ["chat:1"], lifecycle: "on_demand", roles: [], name: "gemma", state: "ready" }]);
  useSessionStore().me = { name: "Jess", role: "member", via: "session" };
  const w = mount(AdminScreen, { attachTo: document.body });
  await flushPromises();
  expect(w.find('[data-engine="gemma"]').exists()).toBe(false);
  expect(w.text()).not.toContain("Engines");
});

test("an unreachable server says so", async () => {
  api.listUsers.mockRejectedValue(new TypeError("Failed to fetch"));
  const w = mount(AdminScreen, { attachTo: document.body });
  await flushPromises();
  expect(w.get("[role=alert]").text()).toBe("Can't reach airlie: Failed to fetch");
});

test("inviting sends name, role and login, then shows the link in a box with Copy link", async () => {
  const w = await open();
  await w.get("#invite-name").setValue("  Marcus ");
  await w.get("[data-role=admin]").trigger("click");
  await w.get("#invite-login").setValue(" marcus@github ");
  await w.get("form").trigger("submit");
  await flushPromises();
  expect(api.createInvite).toHaveBeenCalledWith({ name: "Marcus", role: "admin", login: "marcus@github" }, { quiet401: false });
  const box = w.get("[data-link-box]");
  expect(box.text()).toContain("Link for Marcus. It works once, for a day.");
  expect(w.get("[data-invite-url]").text()).toBe(new URL("/join/tok123", location.href).href);
  expect(box.findAll("button").map((b) => b.text())).toEqual(["Copy link"]);
  expect((w.get("#invite-name").element as HTMLInputElement).value).toBe("");
  expect(w.text()).not.toContain("no longer signed in by itself"); // there were people already
});

test("an invite without a login leaves the login out", async () => {
  const w = await open();
  await w.get("#invite-name").setValue("Marcus");
  await w.get("form").trigger("submit");
  await flushPromises();
  expect(api.createInvite).toHaveBeenCalledWith({ name: "Marcus", role: "member", login: null }, { quiet401: false });
});

test("Copy link copies the link", async () => {
  const writeText = vi.fn(async () => {});
  vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
  const w = await open();
  await clickButton(row(w, "Jess"), "New link");
  await clickButton(w.get("[data-link-box]"), "Copy link");
  expect(writeText).toHaveBeenCalledWith(new URL("/join/again", location.href).href);
  expect(w.get("[data-link-box]").text()).toContain("Copied");
});

test("Copy link falls back to the browser's copy command where there is no clipboard", async () => {
  vi.stubGlobal("navigator", { ...navigator, clipboard: undefined });
  const exec = vi.fn(() => true);
  (document as unknown as { execCommand: unknown }).execCommand = exec;
  const w = await open();
  await clickButton(row(w, "Jess"), "New link");
  await clickButton(w.get("[data-link-box]"), "Copy link");
  expect(exec).toHaveBeenCalledWith("copy");
  expect(w.get("[data-link-box]").text()).toContain("Copied");
});

test("New link shows a fresh link for that person", async () => {
  const w = await open();
  await clickButton(row(w, "Jess"), "New link");
  expect(api.inviteAgain).toHaveBeenCalledWith("u2", { quiet401: false });
  expect(w.get("[data-link-box]").text()).toContain("Link for Jess.");
});

test("Revoke asks first with its own wording, and does nothing on No", async () => {
  const w = await open();
  await clickButton(row(w, "Jess"), "Revoke");
  expect(confirmState.open).toBe(true);
  expect(confirmState.title).toBe("Revoke Jess?");
  expect(confirmState.confirmLabel).toBe("Revoke");
  expect(confirmState.message).toBe("Remove Jess? Their passkeys and sessions end now.");
  expect(api.deleteUser).not.toHaveBeenCalled();
  answerConfirm(false);
  await flushPromises();
  expect(api.deleteUser).not.toHaveBeenCalled();
});

test("Revoke, once confirmed, removes the person and reloads the list", async () => {
  const w = await open();
  await clickButton(row(w, "Jess"), "Revoke");
  api.listUsers.mockResolvedValue([NOAH, MARCUS]);
  answerConfirm(true);
  await flushPromises();
  expect(api.deleteUser).toHaveBeenCalledWith("u2", { quiet401: false });
  expect(w.find('[data-person="Jess"]').exists()).toBe(false);
  expect(w.get("[data-count]").text()).toBe("2");
});

test("a failed invite says why; a non-admin's says only admins can", async () => {
  const w = await open();
  api.createInvite.mockRejectedValueOnce(new ApiError(409, "a user with login 'x' already exists"));
  await w.get("#invite-name").setValue("X");
  await w.get("form").trigger("submit");
  await flushPromises();
  expect(w.get("[data-invite-error]").text()).toBe("a user with login 'x' already exists");
  api.createInvite.mockRejectedValueOnce(new ApiError(403, "admins only"));
  await w.get("form").trigger("submit");
  await flushPromises();
  expect(w.get("[data-invite-error]").text()).toBe("Only admins can invite.");
});

test("inviting the first person hands the Mac over, and says so beside the link", async () => {
  const w = await open([]);
  expect(w.text()).toContain("Nobody yet");
  await w.get("#invite-name").setValue("Noah");
  await w.get("form").trigger("submit");
  await flushPromises();
  expect(w.get("[data-link-box]").text()).toContain(
    "That was the first person, so this Mac is no longer signed in by itself. Open the link to create a passkey, then come back here as that person.",
  );
  expect(w.find("[data-invite-url]").exists()).toBe(true);
});

test("a refused Revoke says why beside the list: the server's sentence, or a friendly line for a 403", async () => {
  const w = await open();
  api.deleteUser.mockRejectedValueOnce(new ApiError(409, "cannot remove the last admin"));
  await clickButton(row(w, "Jess"), "Revoke");
  answerConfirm(true);
  await flushPromises();
  expect(w.get("[data-list-error]").text()).toBe("cannot remove the last admin");
  expect(w.find("[data-invite-error]").exists()).toBe(false);
  expect(w.find('[data-person="Jess"]').exists()).toBe(true);

  api.deleteUser.mockRejectedValueOnce(new ApiError(403, "admins only"));
  await clickButton(row(w, "Jess"), "Revoke");
  answerConfirm(true);
  await flushPromises();
  expect(w.get("[data-list-error]").text()).toBe("Only admins can revoke.");

  api.deleteUser.mockResolvedValueOnce(undefined);
  await clickButton(row(w, "Jess"), "Revoke");
  answerConfirm(true);
  await flushPromises();
  expect(w.find("[data-list-error]").exists()).toBe(false); // a good try clears the old complaint
});

test("a failed New link says why beside the list", async () => {
  const w = await open();
  api.inviteAgain.mockRejectedValue(new ApiError(404, "no such user"));
  await clickButton(row(w, "Jess"), "New link");
  expect(w.get("[data-list-error]").text()).toBe("no such user");
});

test("revoking the person a link was for clears that link, and only theirs", async () => {
  const w = await open();
  await clickButton(row(w, "Jess"), "New link");
  expect(w.find("[data-link-box]").exists()).toBe(true);
  await clickButton(row(w, "Marcus"), "Revoke");
  answerConfirm(true);
  await flushPromises();
  expect(w.find("[data-link-box]").exists()).toBe(true); // Jess's link is still good
  await clickButton(row(w, "Jess"), "Revoke");
  answerConfirm(true);
  await flushPromises();
  expect(w.find("[data-link-box]").exists()).toBe(false);
});

test("an invited person appears in the list at once, without a reload", async () => {
  const w = await open([NOAH]);
  api.listUsers.mockResolvedValue([NOAH, { ...MARCUS, credentials: 0 }]);
  await w.get("#invite-name").setValue("Marcus");
  await w.get("form").trigger("submit");
  await flushPromises();
  expect(row(w, "Marcus").text()).toContain("invite waiting");
  expect(w.get("[data-count]").text()).toBe("2");
});

test("after the hand-over the list stays quiet: no empty line, no error from the 401 that follows", async () => {
  const w = await open([]);
  api.listUsers.mockRejectedValue(new ApiError(401, "not signed in"));
  await w.get("#invite-name").setValue("Noah");
  await w.get("form").trigger("submit");
  await flushPromises();
  expect(w.find("[data-link-box]").exists()).toBe(true);
  expect(w.text()).not.toContain("Nobody yet");
  expect(w.text()).not.toContain("Can't reach airlie");
  expect(api.listUsers).toHaveBeenLastCalledWith({ quiet401: true });
});

test("during the hand-over window New link, a second Invite and Revoke are quiet about a 401 (outside it they are not)", async () => {
  const w = await open();
  useBootstrapStore().open = true; // the window, as the hand-over leaves it
  await clickButton(row(w, "Jess"), "New link");
  expect(api.inviteAgain).toHaveBeenLastCalledWith("u2", { quiet401: true });
  await w.get("#invite-name").setValue("Zed");
  await w.get("form").trigger("submit");
  await flushPromises();
  expect(api.createInvite).toHaveBeenLastCalledWith(expect.objectContaining({ name: "Zed" }), { quiet401: true });
  useBootstrapStore().open = true; // (a list with people closed it again)
  await clickButton(row(w, "Jess"), "Revoke");
  answerConfirm(true);
  await flushPromises();
  expect(api.deleteUser).toHaveBeenLastCalledWith("u2", { quiet401: true });
});

test("the window ends with the Admin page and an empty list elsewhere cannot reopen it", async () => {
  const w = await open([]);
  expect(useBootstrapStore().open).toBe(true);
  w.unmount();
  expect(useBootstrapStore().open).toBe(false);
});

const ENGINE = { kind: "engine", detail: "", progress: null, holders: [], lifecycle: "on_demand", roles: [] };

test("the Engines table lists each engine with its state, lifecycle and what holds it", async () => {
  engineApi.listEngines.mockResolvedValue([
    { ...ENGINE, name: "gemma", state: "ready", holders: ["chat:1"], roles: ["chat"] },
    { ...ENGINE, name: "reviewer", state: "waiting", detail: "waiting for memory: chat:1, role:reviewer", lifecycle: "pinned" },
  ]);

  const w = await open();

  const gemma = w.get('[data-engine="gemma"]');
  expect(gemma.text()).toContain("ready");
  expect(gemma.text()).toContain("on_demand");
  expect(gemma.text()).toContain("chat:1");
  const reviewer = w.get('[data-engine="reviewer"]');
  expect(reviewer.text()).toContain("pinned");
  expect(reviewer.text()).toContain("Waiting for memory: chat:1, role:reviewer");
});

test("the Engines table shows a download's progress", async () => {
  engineApi.listEngines.mockResolvedValue([
    { ...ENGINE, name: "reviewer", state: "downloading", progress: { done_bytes: 7.2e9, total_bytes: 19.4e9, rate_bps: 1e7, eta_s: 180 } },
  ]);

  const w = await open();

  expect(w.get('[data-engine="reviewer"]').text()).toContain("Downloading reviewer: 7.2 of 19.4 GB, 3 min left");
  expect(w.find('[data-engine="reviewer"] [role=progressbar]').exists()).toBe(true);
});

test("the Engines table says it is loading before the first answer", async () => {
  engineApi.listEngines.mockReturnValue(new Promise(() => {}));

  const w = await open();

  expect(w.text()).toContain("Loading engines");
});

test("the Engines table says when there are no engines", async () => {
  const w = await open();

  expect(w.text()).toContain("No engines are set up.");
  expect(w.find("table").exists()).toBe(false);
});

test("a failed engines fetch is said, and Retry asks again", async () => {
  engineApi.listEngines.mockRejectedValueOnce(new Error("HTTP 503"));
  const w = await open();
  expect(w.text()).toContain("Can't reach the engines: HTTP 503");
  engineApi.listEngines.mockResolvedValue([{ ...ENGINE, name: "gemma", state: "ready" }]);

  await clickButton(w, "Retry");

  expect(w.text()).not.toContain("Can't reach the engines");
  expect(w.find('[data-engine="gemma"]').exists()).toBe(true);
});

const GEMMA = { id: "google/gemma", label: "Gemma", allowed: true, live: true };
const OLD = { id: "old-model", label: "Old model", allowed: false, live: false };

test("the Models section lists each model with its id, label, live badge and an Allowed in airlie switch", async () => {
  modelApi.listModels.mockResolvedValue([GEMMA, OLD]);
  const w = await open();
  const gemma = w.get('[data-model="google/gemma"]');
  expect(gemma.text()).toContain("Gemma");
  expect(gemma.text()).toContain("google/gemma");
  expect(gemma.text()).toContain("live");
  expect(gemma.get("[role=switch]").attributes("aria-checked")).toBe("true");
  expect(gemma.get("[role=switch]").attributes("aria-label")).toBe("Allowed in airlie");
  const old = w.get('[data-model="old-model"]');
  expect(old.text()).toContain("not live");
  expect(old.get("[role=switch]").attributes("aria-checked")).toBe("false");
});

test("switching Allowed in airlie PATCHes the model and shows the new state", async () => {
  modelApi.listModels.mockResolvedValue([GEMMA]);
  const w = await open();
  await w.get('[data-model="google/gemma"] [role=switch]').trigger("click");
  await flushPromises();
  expect(modelApi.setModelAllowed).toHaveBeenCalledWith("google/gemma", false);
  expect(w.get('[data-model="google/gemma"] [role=switch]').attributes("aria-checked")).toBe("false");
});

test("a refused switch keeps the old state and says why", async () => {
  modelApi.listModels.mockResolvedValue([GEMMA]);
  modelApi.setModelAllowed.mockRejectedValue(new Error("disk full"));
  const w = await open();
  await w.get('[data-model="google/gemma"] [role=switch]').trigger("click");
  await flushPromises();
  expect(w.get('[data-model="google/gemma"] [role=switch]').attributes("aria-checked")).toBe("true");
  expect(w.get("[data-models-error]").text()).toContain("disk full");
});

test("with no models the Models section says so, and a member sees no Models section", async () => {
  const w = await open();
  expect(w.text()).toContain("No models yet.");
  w.unmount();
  document.body.innerHTML = "";
  setActivePinia(createPinia());
  api.listUsers.mockRejectedValue(new ApiError(403, "admins only"));
  modelApi.listModels.mockResolvedValue([GEMMA]);
  useSessionStore().me = { name: "Jess", role: "member", via: "session" };
  const m = mount(AdminScreen, { attachTo: document.body });
  await flushPromises();
  expect(m.find("[data-model]").exists()).toBe(false);
  expect(m.text()).not.toContain("Models");
});
