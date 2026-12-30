import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import SettingsScreen from "./SettingsScreen.vue";
import { panelServer } from "@/test-utils/chat-panel";

const Blank = { template: "<div />" };

afterEach(() => {
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

test("settings offers pairing and Telegram as separate features, and no local-checkout pin", async () => {
  setActivePinia(createPinia());
  panelServer();
  const inner = globalThis.fetch as typeof fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, req?: RequestInit) => {
      if (url === "/v1/airlie/devices" || url === "/v1/airlie/chat/approvals") return Response.json([]);
      if (url === "/v1/auth/telegram/mine") return Response.json({ code: "link-me" }, { status: 201 });
      if (url === "/v1/airlie/devices/pair") return Response.json({ code: "pair-me" }, { status: 201 });
      return inner(url, req);
    }),
  );
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: "/:rest(.*)*", component: Blank }] });
  const w = mount(SettingsScreen, { global: { plugins: [router] }, attachTo: document.body });
  await flushPromises();
  expect(w.get('[aria-label="Pairing"]').text()).toContain("Pair a device");
  expect(w.get('[aria-label="Pairing"]').text()).toContain("supports a Mac today");
  expect(w.get('[aria-label="Pairing"]').text()).not.toContain("Link Telegram");
  expect(w.get('[aria-label="Integrations"]').text()).toContain("Link Telegram");
  expect(w.text()).not.toContain("Pin a local checkout");
  await w.get('[aria-label="Integrations"] button').trigger("click");
  await flushPromises();
  expect(w.text()).toContain("Linking code: link-me");
  // F9: the code is a bearer credential — the screen says so in plain words, once.
  expect(w.text()).toContain("grants full access to your airlie account");
  expect(w.text()).toContain("never use a code you did not ask for");
  await w.get('[aria-label="Pairing"] button').trigger("click");
  await flushPromises();
  expect(w.text()).toContain("Pairing code: pair-me");
});
