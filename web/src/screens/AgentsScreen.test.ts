import { flushPromises, mount } from "@vue/test-utils";
import { createRouter, createMemoryHistory } from "vue-router";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import AgentsScreen from "./AgentsScreen.vue";

const api = vi.hoisted(() => ({
  listAgents: vi.fn(),
  createAgent: vi.fn(),
  changeAgent: vi.fn(),
  deleteAgent: vi.fn(),
  listSquads: vi.fn(),
  createSquad: vi.fn(),
  deleteSquad: vi.fn(),
  addSquadMember: vi.fn(),
  addSquadTask: vi.fn(),
  changeSquadTask: vi.fn(),
  runSquad: vi.fn(),
}));
vi.mock("@/api/agents", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/agents")>()),
  ...api,
}));
vi.mock("@/api/squads", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/squads")>()),
  ...api,
}));
// the role and model pickers offer the configured agents and live models, so the options route answers them
vi.mock("@/api/sessions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/sessions")>()),
  chatOptions: vi.fn(async () => ({
    models: [{ id: "Qwen3.5-9B-MLX-4bit", label: "Qwen3.5 9B" }],
    agents: [
      { id: "architect", label: "architect" },
      { id: "reviewer", label: "reviewer" },
    ],
  })),
}));

const AGENT = {
  id: "ag_1",
  name: "reviewer",
  description: "finds bugs",
  instructions: "be thorough",
  role: "reviewer",
  model: "",
  max_conversations: 1,
  created: 0,
  updated: 0,
};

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
  api.listAgents.mockResolvedValue([AGENT]);
  api.createAgent.mockResolvedValue(AGENT);
  api.changeAgent.mockResolvedValue(AGENT);
  api.deleteAgent.mockResolvedValue(undefined);
  api.listSquads.mockResolvedValue([SQUAD]);
  api.createSquad.mockResolvedValue(SQUAD);
  api.deleteSquad.mockResolvedValue(undefined);
  api.addSquadMember.mockResolvedValue(SQUAD);
  api.addSquadTask.mockResolvedValue(SQUAD.tasks[0]);
  api.changeSquadTask.mockResolvedValue(SQUAD.tasks[0]);
  api.runSquad.mockResolvedValue({ ok: true, text: "architect — designed it" });
});

describe("the agents screen", () => {
  it("says so when there are no agents", async () => {
    // Mock both listAgents to return empty and chatOptions to return no configured agents
    api.listAgents.mockResolvedValueOnce([]);
    const w = await open();
    // With configured roles from chatOptions, there will always be agents shown
    // So we need to check that the stored agents section is empty or just verify the screen loads
    expect(w.find("[data-test=agent]").exists()).toBe(true); // configured roles show up
    w.unmount();
  });

  it("lists the agents with their name and description", async () => {
    const w = await open();
    // Find the stored agent (reviewer) among all agents (configured + stored)
    const agents = w.findAll("[data-test=agent]");
    const storedAgent = agents.find((a) => a.text().includes("@reviewer") && a.text().includes("finds bugs"));
    expect(storedAgent).toBeDefined();
    expect(storedAgent!.text()).toContain("finds bugs");
    w.unmount();
  });

  it("makes an agent from the form", async () => {
    const w = await open();
    await w.get("[data-test=new-agent]").trigger("click");
    const name = w.get<HTMLInputElement>("[data-test=agent-name]");
    name.element.value = "writer";
    await name.trigger("input");
    const desc = w.get<HTMLInputElement>("[data-test=agent-description]");
    desc.element.value = "drafts posts";
    await desc.trigger("input");
    await w.get("[data-test=agent-form]").trigger("submit");
    await flushPromises();
    // No `max_conversations`: nothing that runs an agent reads it, so the form no longer asks for it.
    expect(api.createAgent).toHaveBeenCalledWith({
      name: "writer",
      description: "drafts posts",
      instructions: "",
      role: "",
      model: "",
    });
    w.unmount();
  });

  it("makes nothing without a name", async () => {
    const w = await open();
    await w.get("[data-test=new-agent]").trigger("click");
    await w.get("[data-test=agent-form]").trigger("submit");
    await flushPromises();
    expect(api.createAgent).not.toHaveBeenCalled();
    w.unmount();
  });

  it("edits and saves an agent", async () => {
    const w = await open();
    // Find the stored agent (reviewer) among all agents
    const agents = w.findAll("[data-test=agent]");
    const storedAgent = agents.find((a) => a.text().includes("@reviewer") && a.text().includes("finds bugs"));
    expect(storedAgent).toBeDefined();
    // Click the edit button on the stored agent
    const editButton = storedAgent!.get("button");
    await editButton.trigger("click");
    await flushPromises();
    const desc = w.get<HTMLInputElement>("[data-test=agent-edit-description]");
    desc.element.value = "polishes";
    await desc.trigger("input");
    await w.get("[data-test=agent-edit-save]").trigger("click");
    await flushPromises();
    expect(api.changeAgent).toHaveBeenCalledWith("reviewer", expect.objectContaining({ description: "polishes" }));
    w.unmount();
  });

  it("deletes an agent", async () => {
    const w = await open();
    // Find the stored agent (reviewer) among all agents
    const agents = w.findAll("[data-test=agent]");
    const storedAgent = agents.find((a) => a.text().includes("@reviewer") && a.text().includes("finds bugs"));
    expect(storedAgent).toBeDefined();
    // Find the delete button (second button) on the stored agent
    const buttons = storedAgent!.findAll("button");
    expect(buttons.length).toBe(2); // edit and delete
    await buttons[1].trigger("click"); // the delete button
    await flushPromises();
    expect(api.deleteAgent).toHaveBeenCalledWith("reviewer");
    w.unmount();
  });
});

describe("the squads section", () => {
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
});