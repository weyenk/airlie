<script setup lang="ts">
// The agents screen: a person's own agents (each a name, instructions and the role it starts from) on top,
// and the squads below — a leader and the agents it hands work to. Making, changing and deleting happen
// here; the work itself happens in a chat that @names an agent or runs a squad.

import { Plus, Trash2, Users, UserRound } from "lucide-vue-next";
import { computed, onMounted, reactive, ref } from "vue";
import { ApiError } from "@/api";
import { changeAgent, createAgent, deleteAgent, listAgents } from "@/api/agents";
import type { Agent } from "@/api/agents";
import { addSquadMember, addSquadTask, changeSquadTask, createSquad, deleteSquad, listSquads, runSquad } from "@/api/squads";
import type { Squad, SquadTaskStatus } from "@/api/squads";
import ErrorBanner from "@/components/ErrorBanner.vue";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useSessionInfo } from "@/stores/sessionInfo";

const info = useSessionInfo();
const errorText = ref("");
const loading = ref(true);

// ---- agents ----
const agents = ref<Agent[]>([]);
const makingAgent = ref(false);
const agentName = ref("");
const agentDescription = ref("");
const agentInstructions = ref("");
const agentRole = ref("");
const agentModel = ref("");
const agentMax = ref(1);
/** The agent whose detail is open (empty: none). */
const openAgent = ref<string | null>(null);

// ---- squads ----
const squads = ref<Squad[]>([]);
const open = ref<string | null>(null);
const making = ref(false);
const name = ref("");
const leader = ref("");
const description = ref("");
const subject = ref("");
const joining = reactive<Record<string, string>>({});
const running = ref("");
const reports = reactive<Record<string, string>>({});
const brief = ref("");

/** The roles a person may start an agent from: the configured ones the chat can address. */
const roleOptions = computed(() => info.options.agents.map((a) => a.id));
/** The models offered for an agent's override: the chat's live models. */
const modelOptions = computed(() => info.options.models.map((m) => m.id));

/** All agents the person can address: the configured roles plus their own stored agents. */
const allAgents = computed(() => {
  const configured = info.options.agents.map((a) => ({
    id: `role-${a.id}`,
    name: a.id,
    description: "",
    instructions: "",
    role: a.id,
    model: "",
    max_conversations: 1,
    created: 0,
    updated: 0,
    isConfigured: true,
  }));
  const stored = agents.value.map((a) => ({ ...a, isConfigured: false }));
  // Merge: stored agents override configured ones with the same name
  const byName = new Map<string, typeof configured[0] | typeof stored[0]>();
  for (const a of configured) byName.set(a.name, a);
  for (const a of stored) byName.set(a.name, a);
  return Array.from(byName.values());
});

function say(e: unknown): void {
  errorText.value = e instanceof ApiError ? e.message : `Can't reach airlie: ${(e as Error).message}`;
}

async function load(): Promise<void> {
  loading.value = true;
  try {
    const [a, s] = await Promise.all([listAgents(), listSquads()]);
    agents.value = a;
    squads.value = s;
    errorText.value = "";
  } catch (e) {
    say(e);
  } finally {
    loading.value = false;
  }
}

// ---- agent actions ----
async function makeAgent(): Promise<void> {
  if (!agentName.value.trim()) return;
  try {
    const made = await createAgent({
      name: agentName.value.trim(),
      description: agentDescription.value,
      instructions: agentInstructions.value,
      role: agentRole.value,
      model: agentModel.value,
      max_conversations: agentMax.value,
    });
    agentName.value = "";
    agentDescription.value = "";
    agentInstructions.value = "";
    agentRole.value = "";
    agentModel.value = "";
    agentMax.value = 1;
    makingAgent.value = false;
    openAgent.value = made.name;
    await load();
  } catch (e) {
    say(e);
  }
}

async function saveAgent(agent: Agent): Promise<void> {
  try {
    await changeAgent(agent.name, {
      description: agent.description,
      instructions: agent.instructions,
      role: agent.role,
      model: agent.model,
      max_conversations: agent.max_conversations,
    });
    await load();
  } catch (e) {
    say(e);
  }
}

async function removeAgent(agent: Agent): Promise<void> {
  try {
    await deleteAgent(agent.name);
    if (openAgent.value === agent.name) openAgent.value = null;
    await load();
  } catch (e) {
    say(e);
  }
}

// ---- squad actions ----
async function make(): Promise<void> {
  if (!name.value.trim() || !leader.value) return;
  try {
    const made = await createSquad({ name: name.value.trim(), leader: leader.value, description: description.value });
    name.value = "";
    leader.value = "";
    description.value = "";
    making.value = false;
    open.value = made.name;
    await load();
  } catch (e) {
    say(e);
  }
}

async function join(squad: Squad, member: string): Promise<void> {
  if (!member) return;
  try {
    await addSquadMember(squad.name, member);
    await load();
  } catch (e) {
    say(e);
  }
}

async function add(squad: Squad): Promise<void> {
  if (!subject.value.trim()) return;
  try {
    await addSquadTask(squad.name, { subject: subject.value.trim() });
    subject.value = "";
    await load();
  } catch (e) {
    say(e);
  }
}

async function move(squad: Squad, id: string, ev: Event): Promise<void> {
  const value = (ev.target as HTMLSelectElement).value as SquadTaskStatus;
  if (!value) return;
  try {
    await changeSquadTask(squad.name, id, { status: value });
    await load();
  } catch (e) {
    say(e);
  }
}

async function remove(squad: Squad): Promise<void> {
  try {
    await deleteSquad(squad.name);
    if (open.value === squad.name) open.value = null;
    await load();
  } catch (e) {
    say(e);
  }
}

async function run(squad: Squad, brief: string): Promise<void> {
  if (!brief.trim() || running.value) return;
  running.value = squad.name;
  errorText.value = "";
  try {
    reports[squad.name] = (await runSquad(squad.name, brief.trim())).text;
    await load();
  } catch (e) {
    say(e);
  } finally {
    running.value = "";
  }
}

const NEXT: Record<SquadTaskStatus, SquadTaskStatus | null> = {
  pending: "in_progress",
  in_progress: "done",
  done: null,
};

onMounted(async () => {
  info.loadOptions();
  await load();
});
</script>

<template>
  <div class="mx-auto w-full max-w-[1100px] px-6 py-8">
    <ErrorBanner
      v-if="errorText"
      :error="errorText"
    />

    <!-- ---- agents ---- -->
    <header class="mb-4 flex items-start justify-between gap-4">
      <div>
        <h1 class="m-0 text-2xl font-semibold">
          Agents
        </h1>
        <p class="m-0 mt-1 text-sm text-muted-foreground">
          Your agents: each a name, instructions and the role it starts from. Mention one with @name in a
          chat and the chat model routes the question to it.
        </p>
      </div>
      <Button
        data-test="new-agent"
        @click="makingAgent = !makingAgent"
      >
        <Plus class="size-4" /> New agent
      </Button>
    </header>

    <form
      v-if="makingAgent"
      data-test="agent-form"
      class="mb-6 flex flex-col gap-3 rounded-xl border border-border bg-card p-4"
      @submit.prevent="makeAgent"
    >
      <div class="flex flex-wrap gap-3">
        <label class="flex min-w-[12rem] flex-1 flex-col gap-1 text-xs">
          Name
          <Input
            v-model="agentName"
            data-test="agent-name"
            placeholder="my-agent"
          />
        </label>
        <label class="flex min-w-[14rem] flex-[2] flex-col gap-1 text-xs">
          What it is for (shown to the chat model and other agents)
          <Input
            v-model="agentDescription"
            data-test="agent-description"
            placeholder="Reviews code for best practices and potential bugs."
          />
        </label>
      </div>
      <label class="flex flex-col gap-1 text-xs">
        Working instructions (optional)
        <textarea
          v-model="agentInstructions"
          data-test="agent-instructions"
          rows="3"
          class="rounded-md border border-input bg-card px-2 py-1.5 text-sm"
          placeholder="What it is responsible for and how it should hand back results."
        />
      </label>
      <div class="flex flex-wrap gap-3">
        <label class="flex min-w-[10rem] flex-1 flex-col gap-1 text-xs">
          Start from a role
          <select
            v-model="agentRole"
            data-test="agent-role"
            class="rounded-md border border-input bg-card px-2 py-1.5 text-sm"
          >
            <option value="">No role</option>
            <option
              v-for="r in roleOptions"
              :key="r"
              :value="r"
            >{{ r }}</option>
          </select>
        </label>
        <label class="flex min-w-[10rem] flex-1 flex-col gap-1 text-xs">
          Model (optional override)
          <select
            v-model="agentModel"
            data-test="agent-model"
            class="rounded-md border border-input bg-card px-2 py-1.5 text-sm"
          >
            <option value="">Inherit</option>
            <option
              v-for="m in modelOptions"
              :key="m"
              :value="m"
            >{{ m }}</option>
          </select>
        </label>
        <label class="flex min-w-[8rem] flex-col gap-1 text-xs">
          Conversations at once
          <Input
            v-model.number="agentMax"
            data-test="agent-max"
            type="number"
            min="1"
            max="10"
          />
        </label>
      </div>
      <div class="flex gap-2">
        <Button
          type="submit"
          data-test="agent-save"
        >
          Save agent
        </Button>
        <Button
          type="button"
          variant="outline"
          @click="makingAgent = false"
        >
          Cancel
        </Button>
      </div>
    </form>

    <div
      v-if="loading"
      class="py-6 text-center text-sm text-muted-foreground"
    >
      Loading…
    </div>
    <div
      v-else-if="!allAgents.length"
      data-test="no-agents"
      class="mb-8 rounded-xl border border-dashed border-border p-8 text-center"
    >
      <UserRound class="mx-auto size-6 text-muted-foreground" />
      <p class="m-0 mt-3 text-sm font-medium">
        No agents yet.
      </p>
      <p class="m-0 mt-1 text-xs text-muted-foreground">
        Make one to give a chat a specialist to route to.
      </p>
    </div>

    <ul
      v-else
      class="m-0 mb-8 flex list-none flex-col gap-3 p-0"
    >
      <li
        v-for="a in allAgents"
        :key="a.name"
        data-test="agent"
        class="rounded-xl border border-border bg-card p-4"
      >
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <h2 class="m-0 text-base font-semibold">
              <span class="font-mono">@{{ a.name }}</span>
              <span
                v-if="a.isConfigured"
                class="ml-2 rounded bg-muted px-1.5 py-0.5 text-xs font-normal text-muted-foreground"
              >configured</span>
            </h2>
            <p
              v-if="a.description"
              class="m-0 mt-1 text-sm text-muted-foreground"
            >
              {{ a.description }}
            </p>
            <p class="m-0 mt-1 text-xs text-muted-foreground">
              <template v-if="a.role">
                role {{ a.role }}
              </template>
              <template v-if="a.model">
                · model {{ a.model }}
              </template>
              <template v-if="a.max_conversations > 1">
                · {{ a.max_conversations }} at once
              </template>
            </p>
          </div>
          <div
            v-if="!a.isConfigured"
            class="flex shrink-0 gap-2"
          >
            <Button
              variant="outline"
              size="sm"
              @click="openAgent = openAgent === a.name ? null : a.name"
            >
              {{ openAgent === a.name ? "Hide" : "Edit" }}
            </Button>
            <Button
              variant="outline"
              size="sm"
              :aria-label="`Delete ${a.name}`"
              @click="removeAgent(a)"
            >
              <Trash2 class="size-4" />
            </Button>
          </div>
        </div>

        <div
          v-if="openAgent === a.name && !a.isConfigured"
          class="mt-4 flex flex-col gap-3 border-t border-border pt-3"
        >
          <label class="flex flex-col gap-1 text-xs">
            What it is for
            <Input
              v-model="a.description"
              data-test="agent-edit-description"
            />
          </label>
          <label class="flex flex-col gap-1 text-xs">
            Working instructions
            <textarea
              v-model="a.instructions"
              data-test="agent-edit-instructions"
              rows="3"
              class="rounded-md border border-input bg-card px-2 py-1.5 text-sm"
            />
          </label>
          <div class="flex flex-wrap gap-3">
            <label class="flex min-w-[10rem] flex-1 flex-col gap-1 text-xs">
              Role
              <select
                v-model="a.role"
                data-test="agent-edit-role"
                class="rounded-md border border-input bg-card px-2 py-1.5 text-sm"
              >
                <option value="">No role</option>
                <option
                  v-for="r in roleOptions"
                  :key="r"
                  :value="r"
                >{{ r }}</option>
              </select>
            </label>
            <label class="flex min-w-[10rem] flex-1 flex-col gap-1 text-xs">
              Model
              <select
                v-model="a.model"
                data-test="agent-edit-model"
                class="rounded-md border border-input bg-card px-2 py-1.5 text-sm"
              >
                <option value="">Inherit</option>
                <option
                  v-for="m in modelOptions"
                  :key="m"
                  :value="m"
                >{{ m }}</option>
              </select>
            </label>
            <label class="flex min-w-[8rem] flex-col gap-1 text-xs">
              Conversations at once
              <Input
                v-model.number="a.max_conversations"
                data-test="agent-edit-max"
                type="number"
                min="1"
                max="10"
              />
            </label>
          </div>
          <div>
            <Button
              size="sm"
              data-test="agent-edit-save"
              @click="saveAgent(a)"
            >
              Save
            </Button>
          </div>
        </div>
      </li>
    </ul>

    <!-- ---- squads ---- -->
    <header class="mb-4 flex items-start justify-between gap-4 border-t border-border pt-6">
      <div>
        <h2 class="m-0 text-xl font-semibold">
          Squads
        </h2>
        <p class="m-0 mt-1 text-sm text-muted-foreground">
          A squad is a leader and the agents it hands work to. Run one and each member takes the next task
          that is free, works it, and reports to the others.
        </p>
      </div>
      <Button
        data-test="new-squad"
        @click="making = !making"
      >
        <Plus class="size-4" /> New squad
      </Button>
    </header>

    <form
      v-if="making"
      data-test="squad-form"
      class="mb-6 flex flex-wrap items-end gap-3 rounded-xl border border-border bg-card p-4"
      @submit.prevent="make"
    >
      <label class="flex flex-col gap-1 text-xs">
        Name
        <Input
          v-model="name"
          data-test="squad-name"
          placeholder="ship-it"
        />
      </label>
      <label class="flex flex-col gap-1 text-xs">
        Leader
        <select
          v-model="leader"
          data-test="squad-leader"
          class="rounded-md border border-input bg-card px-2 py-1.5 text-sm"
        >
          <option value="">pick one</option>
          <option
            v-for="a in agents"
            :key="a.name"
            :value="a.name"
          >{{ a.name }}</option>
        </select>
      </label>
      <label class="flex min-w-[16rem] flex-1 flex-col gap-1 text-xs">
        What it is for
        <Input
          v-model="description"
          data-test="squad-description"
        />
      </label>
      <Button type="submit">
        Create
      </Button>
    </form>

    <div
      v-if="!squads.length"
      data-test="no-squads"
      class="rounded-xl border border-dashed border-border p-8 text-center"
    >
      <Users class="mx-auto size-6 text-muted-foreground" />
      <p class="m-0 mt-3 text-sm font-medium">
        No squads yet.
      </p>
    </div>

    <ul
      v-else
      class="m-0 flex list-none flex-col gap-3 p-0"
    >
      <li
        v-for="s in squads"
        :key="s.name"
        data-test="squad"
        class="rounded-xl border border-border bg-card p-4"
      >
        <div class="flex items-start justify-between gap-3">
          <div>
            <h3 class="m-0 text-base font-semibold">
              {{ s.name }}
            </h3>
            <p
              v-if="s.description"
              class="m-0 mt-1 text-sm text-muted-foreground"
            >
              {{ s.description }}
            </p>
            <p class="m-0 mt-1 text-xs text-muted-foreground">
              leader {{ s.leader }}
              <template v-if="s.members.length">
                · {{ s.members.join(", ") }}
              </template>
            </p>
          </div>
          <div class="flex gap-2">
            <Button
              variant="outline"
              size="sm"
              @click="open = open === s.name ? null : s.name"
            >
              {{ open === s.name ? "Hide" : "Tasks" }}
            </Button>
            <Button
              variant="outline"
              size="sm"
              @click="remove(s)"
            >
              Delete
            </Button>
          </div>
        </div>

        <div
          v-if="open === s.name"
          class="mt-4 border-t border-border pt-3"
        >
          <ul class="m-0 flex list-none flex-col gap-2 p-0">
            <li
              v-for="t in s.tasks"
              :key="t.id"
              data-test="task"
              class="flex items-center gap-2 text-sm"
            >
              <span :class="['rounded px-1.5 py-0.5 text-xs', t.status === 'done' ? 'bg-muted text-muted-foreground' : 'bg-chip']">
                {{ t.status }}
              </span>
              <span :class="[t.status === 'done' ? 'line-through text-muted-foreground' : '']">{{ t.subject }}</span>
              <select
                v-if="NEXT[t.status]"
                :aria-label="`Move ${t.subject}`"
                class="ml-auto rounded border-0 bg-chip px-1.5 py-0.5 text-xs"
                @change="move(s, t.id, $event)"
              >
                <option value="">
                  move to…
                </option>
                <option :value="NEXT[t.status]!">
                  {{ NEXT[t.status] }}
                </option>
              </select>
            </li>
          </ul>
          <form
            class="mt-3 flex gap-2"
            @submit.prevent="add(s)"
          >
            <Input
              v-model="subject"
              data-test="task-subject"
              placeholder="What needs doing"
            />
            <Button
              type="submit"
              size="sm"
              :disabled="!subject.trim()"
            >
              <Plus class="size-4" /> Add
            </Button>
          </form>
          <form
            class="mt-2 flex gap-2"
            @submit.prevent="join(s, joining[s.name] ?? '')"
          >
            <select
              v-model="joining[s.name]"
              :aria-label="`Add a member to ${s.name}`"
              class="rounded border border-input bg-card px-2 py-1 text-xs"
            >
              <option value="">
                add a member
              </option>
              <option
                v-for="a in agents"
                :key="a.name"
                :value="a.name"
              >
                {{ a.name }}
              </option>
            </select>
            <Button
              type="submit"
              size="sm"
              :disabled="!joining[s.name]"
            >
              Add
            </Button>
          </form>

          <form
            class="mt-3 flex gap-2 border-t border-border pt-3"
            @submit.prevent="run(s, brief)"
          >
            <Input
              v-model="brief"
              data-test="squad-brief"
              placeholder="What should the squad do"
            />
            <Button
              type="submit"
              size="sm"
              data-test="run-squad"
              :disabled="!brief.trim() || running === s.name"
            >
              {{ running === s.name ? "Running…" : "Run" }}
            </Button>
          </form>
          <pre
            v-if="reports[s.name]"
            data-test="run-report"
            class="m-0 mt-3 overflow-x-auto whitespace-pre-wrap rounded-lg bg-chip p-3 text-xs"
          >{{ reports[s.name] }}</pre>
        </div>
      </li>
    </ul>
  </div>
</template>