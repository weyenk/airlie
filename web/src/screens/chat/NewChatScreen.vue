<script setup lang="ts">
import { useElementBounding } from "@vueuse/core";
import { ArrowUp, Check, ChevronDown } from "lucide-vue-next";
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { chatSkills, type Skill } from "@/api/chat";
import { listBranches, listLocations, type LocationRow } from "@/api/locations";
import { updateSession } from "@/api/sessions";
import AttachTray from "./AttachTray.vue";
import GitModeMenu from "./GitModeMenu.vue";
import PlusMenu from "./PlusMenu.vue";
import SlashMenu from "./SlashMenu.vue";
import PanelLayout from "./panel/PanelLayout.vue";
import { useAttachments } from "./attachments";
import ErrorBanner from "@/components/ErrorBanner.vue";
import { useRepositories } from "@/stores/repositories";
import { useSessionInfo } from "@/stores/sessionInfo";
import { useSessions } from "@/stores/sessions";
import { useTurns } from "@/stores/turns";

const router = useRouter();
const sessions = useSessions();
const repositories = useRepositories();
const info = useSessionInfo();
const turns = useTurns();
const att = useAttachments();
const picker = ref<HTMLInputElement | null>(null);

const text = ref("");
const query = ref("");
const repo = ref("");
const branch = ref("");
const branches = ref<string[]>([]);
const location = ref("");
const locations = ref<LocationRow[]>([]);
const mode = ref("worktree");
const model = ref("");
const repoOpen = ref(false);
const repoButton = ref<HTMLButtonElement | null>(null);
const { top: repoTop, update: measureRepoButton } = useElementBounding(repoButton, { windowScroll: false });
const failed = ref<Error | undefined>();
const sending = ref(false);
const skills = ref<Skill[]>([]);
const active = ref(0);
const dismissed = ref(false);
const box = ref<HTMLTextAreaElement | null>(null);

const chosen = computed(() => locations.value.find((row) => row.id === location.value));
const repos = computed(() => {
  const extra = locations.value.flatMap((row) => (row.repos ?? []).map((item) => item.name));
  const all = [...new Set([...repositories.shown, ...extra.filter((name) => name.startsWith("local/"))])];
  const q = query.value.trim().toLowerCase();
  return q ? all.filter((name) => name.toLowerCase().includes(q)) : all;
});
const selectable = (row: LocationRow) => row.status === "available" || row.status === "online";
// iOS draws the focus outline 3px outside the box: the margin puts it on the message box's edge, and the smaller left
// padding keeps the model's name under the repository's
const chip =
  "ml-[3px] w-[14rem] max-w-[14rem] truncate overflow-hidden text-ellipsis whitespace-nowrap rounded-md border-0 bg-background py-0.5 pr-1.5 pl-[3px] text-xs text-foreground";
const rowChip =
  "max-w-[14rem] truncate overflow-hidden text-ellipsis whitespace-nowrap rounded-md border-0 bg-background px-1.5 py-0.5 text-xs text-foreground";
const underText = "flex flex-nowrap items-center gap-1.5 pl-[46px]";
const typing = computed(() => /^\/(\S*)$/.exec(text.value));
const shown = computed(() => {
  const prefix = typing.value?.[1].toLowerCase();
  return prefix === undefined ? [] : skills.value.filter((s) => s.name.startsWith(prefix));
});
const menuOpen = computed(() => !!typing.value && !dismissed.value && skills.value.length > 0);

async function loadLocations(): Promise<void> {
  const listed = await listLocations();
  locations.value = listed.locations;
  const chosen = listed.locations.find((row) => row.id === listed.default && row.status === "available");
  if (repo.value.startsWith("local/")) return;
  location.value =
    chosen?.id ?? listed.locations.find((row) => row.status === "available" || row.status === "online")?.id ?? "";
}

async function loadBranches(name: string): Promise<void> {
  if (name.startsWith("local/")) {
    const found = locations.value.flatMap((row) => row.repos ?? []).find((item) => item.name === name);
    branches.value = found?.branch ? [found.branch] : [];
    branch.value = found?.branch ?? "";
    const owner = locations.value.find((row) => (row.repos ?? []).some((item) => item.name === name));
    if (owner) location.value = owner.id;
    return;
  }
  const listed = await listBranches(name);
  branches.value = listed.branches;
  branch.value = listed.default;
}

watch(location, () => {
  if (chosen.value?.type !== "mac") mode.value = "worktree";
});

watch(repo, (name) => {
  failed.value = undefined;
  branches.value = [];
  branch.value = "";
  if (!name) {
    location.value = "";
    return;
  }
  void loadLocations().catch((e: unknown) => {
    failed.value = e instanceof Error ? e : new Error(String(e));
  });
  void loadBranches(name).catch((e: unknown) => {
    failed.value = e instanceof Error ? e : new Error(String(e));
  });
});

watch(
  () => info.options,
  (options) => {
    if (model.value) return;
    model.value = options.default && options.models.some((m) => m.id === options.default) ? options.default : (options.models[0]?.id ?? "");
  },
  { immediate: true },
);

onMounted(() => {
  void att.loadLimits();
  info.loadOptions();
  void loadLocations().catch((e: unknown) => {
    failed.value = e instanceof Error ? e : new Error(String(e));
  });
  void chatSkills()
    .then((listed) => {
      skills.value = listed;
    })
    .catch(() => {
      skills.value = [];
    });
});

function onInput(): void {
  dismissed.value = false;
  active.value = 0;
}

function choose(skill: Skill): void {
  text.value = `/${skill.name} `;
  box.value?.focus();
}

function onKeydown(ev: KeyboardEvent): void {
  if (ev.isComposing) return;
  if (menuOpen.value && shown.value.length) {
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      active.value = (active.value + (ev.key === "ArrowDown" ? 1 : shown.value.length - 1)) % shown.value.length;
      return;
    }
    const top = shown.value[Math.min(active.value, shown.value.length - 1)];
    if ((ev.key === "Enter" || ev.key === "Tab") && !(ev.key === "Enter" && text.value.trim() === `/${top.name}`)) {
      ev.preventDefault();
      choose(top);
      return;
    }
    if (ev.key === "Escape") {
      ev.preventDefault();
      dismissed.value = true;
      return;
    }
  }
  if (ev.key === "Enter" && !ev.shiftKey) {
    ev.preventDefault();
    void submit();
  }
}

function onPick(ev: Event): void {
  const input = ev.target as HTMLInputElement;
  att.addFiles([...(input.files ?? [])]);
  input.value = "";
}

function toggleRepos(): void {
  // an attachment or an error above the message moves the button without resizing it, so measure on every open
  measureRepoButton();
  repoOpen.value = !repoOpen.value;
}

function chooseRepo(name: string): void {
  repo.value = name;
  repoOpen.value = false;
  query.value = "";
}

async function submit(): Promise<void> {
  if (sending.value || !text.value.trim() || !att.ready.value) return;
  if (repo.value && (!branch.value || !location.value)) return;
  if (repo.value.startsWith("local/") && chosen.value?.type !== "mac") return;
  sending.value = true;
  failed.value = undefined;
  const draft = text.value;
  const files = att.pending.value.filter((p) => p.meta).map((p) => p.meta!);
  try {
    const row = repo.value
      ? await sessions.create(
          "repository",
          repo.value,
          location.value,
          branch.value,
          chosen.value?.type === "mac" ? mode.value : undefined,
        )
      : await sessions.create("plain");
    if (model.value && model.value !== (row as { model?: string }).model) await updateSession(row.id, { model: model.value });
    turns.chatFor(row);
    att.take();
    text.value = "";
    // Fire the turn and open the chat at once: the reply streams into the chat screen
    // (the message is pushed optimistically as the turn starts), so the composer's slide
    // happens on creation rather than after the whole reply. A refused turn surfaces there
    // through the Chat's error state.
    void turns.send(row.id, { text: draft, attachments: files });
    await openChat(row.id);
  } catch (e) {
    failed.value = e instanceof Error ? e : new Error(String(e));
    text.value = draft;
    if (files.length) att.restore(files);
  } finally {
    sending.value = false;
  }
}

/** Open a chat from the new-chat box. When the browser supports same-document view
 * transitions, the composer — named `chat-composer` on both screens — slides from the
 * centered new-chat box down to the bottom of the chat screen; otherwise a plain jump. */
async function openChat(sessionId: string): Promise<void> {
  const to = `/chat/${encodeURIComponent(sessionId)}`;
  if ("startViewTransition" in document) {
    document.startViewTransition(async () => {
      await router.push(to);
      await nextTick();
    });
  } else {
    await router.push(to);
  }
}
</script>

<template>
  <PanelLayout :session="null">
    <div class="flex min-h-0 flex-1 flex-col items-center justify-center px-4">
      <form aria-label="New chat" class="flex w-full max-w-[640px] flex-col gap-3" @submit.prevent="submit">
        <ErrorBanner v-if="failed" :error="failed" />
        <div :class="underText">
          <div class="relative">
            <button ref="repoButton" type="button" aria-label="Repository" aria-haspopup="listbox" :aria-expanded="repoOpen" :class="[rowChip, 'inline-flex items-center gap-1 text-left']" @click="toggleRepos">
              <span class="min-w-0 truncate">{{ repo || "No repo" }}</span>
              <ChevronDown aria-hidden="true" class="size-3 flex-none" />
            </button>
            <div
              v-if="repoOpen"
              role="listbox"
              aria-label="Repositories"
              class="absolute bottom-full left-0 z-20 mb-2 flex w-80 flex-col rounded-xl border border-border bg-card p-3 shadow-card"
              :style="{ maxHeight: `min(28rem, calc(${repoTop}px - var(--header-h) - 1rem))` }"
            >
              <p class="m-0 mb-2 text-[11px] font-semibold tracking-[0.14em] text-muted-foreground">REPOSITORY</p>
              <input
                v-model="query"
                type="search"
                aria-label="Search repositories"
                placeholder="Search repositories"
                class="mb-2 w-full flex-none rounded-md border-0 bg-background px-2 py-1 text-xs text-foreground"
              />
              <div class="min-h-0 overflow-y-auto overscroll-contain">
                <button
                  type="button"
                  role="option"
                  :aria-selected="repo === ''"
                  :class="['mb-1 flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left text-sm', repo === '' ? 'bg-muted font-semibold' : 'hover:bg-muted']"
                  @click="chooseRepo('')"
                >
                  <span class="min-w-0 grow truncate">No repo</span>
                  <Check v-if="repo === ''" class="size-4 flex-none" />
                </button>
                <button
                  v-for="name in repos"
                  :key="name"
                  type="button"
                  role="option"
                  :aria-selected="repo === name"
                  :class="['mb-1 flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left text-sm', repo === name ? 'bg-muted font-semibold' : 'hover:bg-muted']"
                  @click="chooseRepo(name)"
                >
                  <span class="min-w-0 grow truncate">{{ name }}</span>
                  <Check v-if="repo === name" class="size-4 flex-none" />
                </button>
              </div>
            </div>
          </div>
          <GitModeMenu
            v-if="repo && branches.length"
            v-model:branch="branch"
            v-model:mode="mode"
            :branches="branches"
            :live="chosen?.type === 'mac'"
          />
          <select v-if="repo" v-model="location" aria-label="Location" :class="rowChip">
            <option v-for="row in locations" :key="row.id" :value="row.id" :disabled="!selectable(row)">
              {{ row.name }}{{ row.reason ? ` — ${row.reason}` : "" }}
            </option>
          </select>
        </div>
        <AttachTray v-if="att.pending.value.length" :items="att.pending.value" @remove="att.remove" />
        <div class="relative">
          <SlashMenu
            v-if="menuOpen"
            :skills="shown"
            :active="Math.min(active, Math.max(shown.length - 1, 0))"
            class="!inset-x-0 !bottom-full !mb-2"
            @choose="choose"
          />
          <div class="flex items-end gap-2" style="view-transition-name: chat-composer">
            <PlusMenu @attach="picker?.click()" />
            <textarea
              ref="box"
              v-model="text"
              aria-label="Message"
              rows="2"
              class="min-h-[38px] flex-1 resize-none rounded-[19px] border border-input bg-card px-3.5 py-[9px] text-base text-foreground outline-none focus:border-ring"
              placeholder="Message airlie"
              @input="onInput"
              @keydown="onKeydown"
            />
            <button
              type="submit"
              aria-label="Send"
              :disabled="sending || !text.trim()"
              class="inline-flex size-[38px] flex-none items-center justify-center rounded-full bg-primary text-primary-foreground disabled:opacity-50"
            >
              <ArrowUp class="size-5" />
            </button>
          </div>
        </div>
        <div v-if="info.options.models.length" :class="underText">
          <select v-model="model" data-model-select aria-label="Model" :class="chip">
            <option v-for="m in info.options.models" :key="m.id" :value="m.id">{{ m.label }}</option>
          </select>
        </div>
        <input ref="picker" type="file" multiple hidden aria-label="Files to attach" @change="onPick" />
      </form>
    </div>
  </PanelLayout>
</template>
