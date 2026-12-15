<script setup lang="ts">
// The squads screen: the squads a person has, each a leader and the agents it hands work to. Making one,
// adding who is on it and moving its tasks happen here; the work itself happens in a chat that @names it.

import { Plus, Users } from "lucide-vue-next";
import { computed, onMounted, reactive, ref } from "vue";
import { ApiError } from "@/api";
import { addSquadMember, addSquadTask, changeSquadTask, createSquad, deleteSquad, listSquads, runSquad } from "@/api/squads";
import type { Squad, SquadTaskStatus } from "@/api/squads";
import ErrorBanner from "@/components/ErrorBanner.vue";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useSessionInfo } from "@/stores/sessionInfo";

const info = useSessionInfo();
const squads = ref<Squad[]>([]);
const errorText = ref("");
const loading = ref(true);
const open = ref<string | null>(null);

// the new-squad form
const making = ref(false);
const name = ref("");
const leader = ref("");
const description = ref("");
// the task being added to the open squad
const subject = ref("");
/** Which member is picked for each squad's "add a member" select, keyed by squad name. */
const joining = reactive<Record<string, string>>({});
/** The squad whose run is in flight (empty: none), and what the last run reported, per squad. */
const running = ref("");
const reports = reactive<Record<string, string>>({});
const brief = ref("");

const agents = computed(() => info.options.agents.map((a) => a.id));

async function load(): Promise<void> {
  loading.value = true;
  try {
    squads.value = await listSquads();
    errorText.value = "";
  } catch (e) {
    errorText.value = e instanceof ApiError ? e.message : `Can't reach airlie: ${(e as Error).message}`;
  } finally {
    loading.value = false;
  }
}

function say(e: unknown): void {
  errorText.value = e instanceof ApiError ? e.message : `Can't reach airlie: ${(e as Error).message}`;
}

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

/** Run the squad for one turn and show what each member did. */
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
    <header class="mb-6 flex items-start justify-between gap-4">
      <div>
        <h1 class="m-0 text-2xl font-semibold">Agents</h1>
        <p class="m-0 mt-1 text-sm text-muted-foreground">
          A squad is a leader and the agents it hands work to. Run one and each member takes the next task
          that is free, works it, and reports to the others.
        </p>
      </div>
      <Button data-test="new-squad" @click="making = !making">
        <Plus class="size-4" /> New squad
      </Button>
    </header>

    <ErrorBanner v-if="errorText" :error="errorText" />

    <form
      v-if="making"
      data-test="squad-form"
      class="mb-6 flex flex-wrap items-end gap-3 rounded-xl border border-border bg-card p-4"
      @submit.prevent="make"
    >
      <label class="flex flex-col gap-1 text-xs">
        Name
        <Input v-model="name" data-test="squad-name" placeholder="ship-it" />
      </label>
      <label class="flex flex-col gap-1 text-xs">
        Leader
        <select v-model="leader" data-test="squad-leader" class="rounded-md border border-input bg-card px-2 py-1.5 text-sm">
          <option value="">pick one</option>
          <option v-for="a in agents" :key="a" :value="a">{{ a }}</option>
        </select>
      </label>
      <label class="flex min-w-[16rem] flex-1 flex-col gap-1 text-xs">
        What it is for
        <Input v-model="description" data-test="squad-description" />
      </label>
      <Button type="submit">Create</Button>
    </form>

    <div v-if="loading" class="py-8 text-center text-sm text-muted-foreground">Loading…</div>
    <div v-else-if="!squads.length" data-test="no-squads" class="rounded-xl border border-dashed border-border p-10 text-center">
      <Users class="mx-auto size-6 text-muted-foreground" />
      <p class="m-0 mt-3 text-sm font-medium">No squads yet.</p>
    </div>

    <ul v-else class="m-0 flex list-none flex-col gap-3 p-0">
      <li
        v-for="s in squads"
        :key="s.name"
        data-test="squad"
        class="rounded-xl border border-border bg-card p-4"
      >
        <div class="flex items-start justify-between gap-3">
          <div>
            <h2 class="m-0 text-base font-semibold">{{ s.name }}</h2>
            <p v-if="s.description" class="m-0 mt-1 text-sm text-muted-foreground">{{ s.description }}</p>
            <p class="m-0 mt-1 text-xs text-muted-foreground">
              leader {{ s.leader }}
              <template v-if="s.members.length"> · {{ s.members.join(", ") }}</template>
            </p>
          </div>
          <div class="flex gap-2">
            <Button variant="outline" size="sm" @click="open = open === s.name ? null : s.name">
              {{ open === s.name ? "Hide" : "Tasks" }}
            </Button>
            <Button variant="outline" size="sm" @click="remove(s)">Delete</Button>
          </div>
        </div>

        <div v-if="open === s.name" class="mt-4 border-t border-border pt-3">
          <ul class="m-0 flex list-none flex-col gap-2 p-0">
            <li v-for="t in s.tasks" :key="t.id" data-test="task" class="flex items-center gap-2 text-sm">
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
                <option value="">move to…</option>
                <option :value="NEXT[t.status]!">{{ NEXT[t.status] }}</option>
              </select>
            </li>
          </ul>
          <form class="mt-3 flex gap-2" @submit.prevent="add(s)">
            <Input v-model="subject" data-test="task-subject" placeholder="What needs doing" />
            <Button type="submit" size="sm" :disabled="!subject.trim()">
              <Plus class="size-4" /> Add
            </Button>
          </form>
          <form class="mt-2 flex gap-2" @submit.prevent="join(s, joining[s.name] ?? '')">
            <select
              v-model="joining[s.name]"
              :aria-label="`Add a member to ${s.name}`"
              class="rounded border border-input bg-card px-2 py-1 text-xs"
            >
              <option value="">add a member</option>
              <option v-for="a in agents" :key="a" :value="a">{{ a }}</option>
            </select>
            <Button type="submit" size="sm" :disabled="!joining[s.name]">Add</Button>
          </form>

          <form class="mt-3 flex gap-2 border-t border-border pt-3" @submit.prevent="run(s, brief)">
            <Input v-model="brief" data-test="squad-brief" placeholder="What should the squad do" />
            <Button type="submit" size="sm" data-test="run-squad" :disabled="!brief.trim() || running === s.name">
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