import { flushPromises, mount } from "@vue/test-utils";
import { createRouter, createMemoryHistory } from "vue-router";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import AgentsScreen from "./AgentsScreen.vue";

const api = vi.hoisted(() => ({
  listSquads: vi.fn(),
  createSquad: vi.fn(),
  deleteSquad: vi.fn(),
  addSquadMember: vi.fn(),
  addSquadTask: vi.fn(),
  changeSquadTask: vi.fn(),
  runSquad: vi.fn(),
}));
vi.mock("@/api/squads", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/squads")>()),
  ...api,
}));
// the leader and member pickers offer the configured agents, so the options route answers them
vi.mock("@/api/sessions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/sessions")>()),
  chatOptions: vi.fn(async () => ({
    models: [],
    agents: [
      { id: "architect", label: "architect" },
      { id: "reviewer", label: "reviewer" },
    ],
  })),
}));

const SQUAD = {
  name: "ship-it",
  leader: "architect",
  description: "the first one",
  created: 0,
  updated: 0,
  members: ["reviewer"],
  tasks: [{ id: "1", subject: "fix the gate", description: "", active_form: "", status: "pending", owner: null, blocked_by: [] }],
};

async function open(body = document.body) {
  const pinia = createPinia();
  setActivePinia(pinia);
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: "/agents", component: AgentsScreen }] });
  await router.push("/agents");
  await router.isReady();
  const w = mount(AgentsScreen, { global: { plugins: [pinia, router] }, attachTo: body });
  await flushPromises();
  return w;
}

beforeAll(() => {
  api.listSquads.mockResolvedValue([SQUAD]);
  api.createSquad.mockResolvedValue(SQUAD);
  api.deleteSquad.mockResolvedValue(undefined);
  api.addSquadMember.mockResolvedValue(SQUAD);
  api.addSquadTask.mockResolvedValue(SQUAD.tasks[0]);
  api.changeSquadTask.mockResolvedValue(SQUAD.tasks[0]);
  api.runSquad.mockResolvedValue({ ok: true, text: "architect — designed it" });
});

describe("the squads screen", () => {
  it("says so when there are no squads", async () => {
    api.listSquads.mockResolvedValueOnce([]);
    const w = await open();
    expect(w.get("[data-test=no-squads]").text()).toContain("No squads yet");
    w.unmount();
  });

  it("lists the squads with their leader and tasks", async () => {
    const w = await open();
    const squad = w.get("[data-test=squad]");
    expect(squad.text()).toContain("ship-it");
    expect(squad.text()).toContain("architect");
    expect(squad.text()).toContain("reviewer");
    w.unmount();
  });

  it("makes a squad from the form", async () => {
    const w = await open();
    await w.get("[data-test=new-squad]").trigger("click");
    const name = w.get<HTMLInputElement>("[data-test=squad-name]");
    name.element.value = "next-one";
    await name.trigger("input");
    const leader = w.get<HTMLSelectElement>("[data-test=squad-leader]");
    leader.element.value = "reviewer";
    await leader.trigger("change");
    await w.get("[data-test=squad-form]").trigger("submit");
    await flushPromises();
    expect(api.createSquad).toHaveBeenCalledWith({ name: "next-one", leader: "reviewer", description: "" });
    w.unmount();
  });

  it("makes nothing without a name", async () => {
    const w = await open();
    await w.get("[data-test=new-squad]").trigger("click");
    const sel = w.get<HTMLSelectElement>("select");
    sel.element.value = "reviewer";
    await sel.trigger("change");
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(api.createSquad).not.toHaveBeenCalled();
    w.unmount();
  });

  it("makes nothing without a leader", async () => {
    const w = await open();
    await w.get("[data-test=new-squad]").trigger("click");
    const name = w.get<HTMLInputElement>("input");
    name.element.value = "next-one";
    await name.trigger("input");
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(api.createSquad).not.toHaveBeenCalled();
    w.unmount();
  });

  it("moves a task forward", async () => {
    const w = await open();
    await w.get("[data-test=squad]").get("button").trigger("click"); // open the task list
    await flushPromises();
    const pick = w.get("[aria-label='Move fix the gate']");
    await pick.setValue("in_progress");
    await flushPromises();
    expect(api.changeSquadTask).toHaveBeenCalledWith("ship-it", "1", { status: "in_progress" });
    w.unmount();
  });

  it("runs the squad and shows what its members did", async () => {
    const w = await open();
    await w.get("[data-test=squad]").get("button").trigger("click"); // open the task list
    await flushPromises();
    const brief = w.get<HTMLInputElement>("[data-test=squad-brief]");
    brief.element.value = "get the gate green";
    await brief.trigger("input");
    await w.get("[data-test=run-squad]").trigger("submit");
    await flushPromises();
    expect(api.runSquad).toHaveBeenCalledWith("ship-it", "get the gate green");
    expect(w.get("[data-test=run-report]").text()).toContain("designed it");
    w.unmount();
  });

  it("offers no run without a brief", async () => {
    const w = await open();
    await w.get("[data-test=squad]").get("button").trigger("click");
    await flushPromises();
    expect((w.get("[data-test=run-squad]").element as HTMLButtonElement).disabled).toBe(true);
    w.unmount();
  });
});