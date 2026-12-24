<script setup lang="ts">
import { Check, ChevronDown, CircleDot, FolderGit2, GitBranch } from "lucide-vue-next";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";

const props = defineProps<{
  branch: string;
  branches: string[];
  mode: string;
  live: boolean;
}>();
const emit = defineEmits<{ "update:branch": [string]; "update:mode": [string] }>();

const open = ref(false);
const root = ref<HTMLElement | null>(null);
const chip =
  "max-w-[14rem] truncate overflow-hidden text-ellipsis whitespace-nowrap rounded-md border-0 bg-background px-1.5 py-0.5 text-xs text-foreground";

const modes = computed(() => [
  {
    id: "live",
    label: "Current branch",
    detail: `Develop directly on ${props.branch || "this branch"}`,
    icon: CircleDot,
    enabled: props.live,
  },
  {
    id: "branch",
    label: "New branch",
    detail: `Create a new branch from ${props.branch || "this branch"}`,
    icon: GitBranch,
    enabled: false,
  },
  {
    id: "worktree",
    label: "Worktree",
    detail: "Creates an isolated copy when you send your first message",
    icon: FolderGit2,
    enabled: true,
  },
]);

function close(): void {
  open.value = false;
}
function onDoc(ev: MouseEvent): void {
  if (!root.value?.contains(ev.target as Node)) close();
}
function onKey(ev: KeyboardEvent): void {
  if (ev.key === "Escape") close();
}
onMounted(() => {
  document.addEventListener("mousedown", onDoc);
  document.addEventListener("keydown", onKey);
});
onBeforeUnmount(() => {
  document.removeEventListener("mousedown", onDoc);
  document.removeEventListener("keydown", onKey);
});

function choose(id: string, enabled: boolean): void {
  if (!enabled) return;
  emit("update:mode", id);
}
</script>

<template>
  <div ref="root" class="relative">
    <button type="button" aria-label="Branch" aria-haspopup="dialog" :aria-expanded="open" :class="[chip, 'inline-flex items-center gap-1']" @click="open = !open">
      <span class="min-w-0 truncate">{{ branch }}</span>
      <ChevronDown aria-hidden="true" class="size-3 flex-none" />
    </button>
    <div
      v-if="open"
      role="dialog"
      aria-label="Git mode"
      class="absolute bottom-full left-0 z-20 mb-2 w-80 rounded-xl border border-border bg-card p-3 shadow-card"
    >
      <p class="m-0 mb-2 text-[11px] font-semibold tracking-[0.14em] text-muted-foreground">GIT MODE</p>
      <button
        v-for="item in modes"
        :key="item.id"
        type="button"
        role="option"
        :aria-selected="mode === item.id"
        :disabled="!item.enabled"
        :class="[
          'mb-1 flex w-full items-start gap-2 rounded-lg px-2 py-2 text-left',
          mode === item.id ? 'bg-muted' : 'hover:bg-muted',
          item.enabled ? '' : 'opacity-45',
        ]"
        @click="choose(item.id, item.enabled)"
      >
        <span class="mt-0.5 inline-flex size-8 flex-none items-center justify-center rounded-lg bg-chip text-chip-foreground">
          <component :is="item.icon" class="size-4" />
        </span>
        <span class="min-w-0 grow">
          <span class="block text-sm font-semibold">{{ item.label }}</span>
          <span class="block text-xs text-muted-foreground">{{ item.detail }}</span>
        </span>
        <Check v-if="mode === item.id" class="mt-1 size-4 flex-none" />
      </button>
      <label class="mt-2 flex items-center gap-2 text-xs text-muted-foreground">
        Base ref
        <select
          aria-label="Base ref"
          class="min-w-0 grow rounded-md border-0 bg-background px-2 py-1 text-xs text-foreground"
          :value="branch"
          @change="emit('update:branch', ($event.target as HTMLSelectElement).value)"
        >
          <option v-for="name in branches" :key="name" :value="name">{{ name }}</option>
        </select>
      </label>
      <label class="mt-2 flex items-center gap-2 text-xs text-muted-foreground opacity-45">
        Branch name
        <input
          aria-label="Branch name"
          disabled
          placeholder="feat/my-feature"
          class="min-w-0 grow rounded-md border border-border bg-card px-2 py-1 text-xs"
        />
      </label>
    </div>
  </div>
</template>
