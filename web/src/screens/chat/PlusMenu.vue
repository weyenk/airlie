<script setup lang="ts">
import {
  Blocks,
  ChevronRight,
  FileText,
  History,
  Link2,
  ListTodo,
  MessagesSquare,
  Paperclip,
  Plug,
  Plus,
  Sparkles,
} from "lucide-vue-next";
import { onBeforeUnmount, onMounted, ref } from "vue";

const emit = defineEmits<{ attach: [] }>();
const open = ref(false);
const root = ref<HTMLElement | null>(null);

const later = [
  { label: "Reference file", detail: "Reference files or folders", icon: FileText },
  { label: "Sessions", detail: "Reference past workspace sessions", icon: MessagesSquare },
  { label: "Extensions", detail: "Reference enabled extensions", icon: Blocks },
  { label: "MCP", detail: "Reference an MCP server", icon: Plug },
  { label: "Skills", detail: "Use specialized skills", icon: Sparkles },
];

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

function attach(): void {
  close();
  emit("attach");
}
</script>

<template>
  <div ref="root" class="relative flex-none">
    <button
      type="button"
      aria-label="Add"
      aria-haspopup="menu"
      :aria-expanded="open"
      title="Add"
      class="inline-flex size-[38px] items-center justify-center rounded-full border border-border bg-card text-foreground hover:bg-muted"
      @click="open = !open"
    >
      <Plus class="size-5" />
    </button>
    <div
      v-if="open"
      role="menu"
      aria-label="Add"
      class="absolute bottom-full left-0 z-20 mb-2 w-96 rounded-xl border border-border bg-card p-1.5 shadow-card"
    >
      <button
        type="button"
        role="menuitem"
        class="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left hover:bg-muted"
        @click="attach"
      >
        <Paperclip class="size-4 flex-none text-muted-foreground" />
        <span class="flex-none text-sm font-medium">Add file</span>
        <span class="min-w-0 flex-1 truncate text-right text-xs text-muted-foreground">Attach or upload files</span>
        <ChevronRight class="size-4 flex-none text-muted-foreground" />
      </button>
      <button
        v-for="item in later"
        :key="item.label"
        type="button"
        role="menuitem"
        disabled
        class="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left opacity-45"
      >
        <component :is="item.icon" class="size-4 flex-none" />
        <span class="flex-none text-sm font-medium">{{ item.label }}</span>
        <span class="min-w-0 flex-1 truncate text-right text-xs">{{ item.detail }}</span>
        <ChevronRight class="size-4 flex-none" />
      </button>
      <div class="my-1 border-t border-border" />
      <button type="button" role="menuitem" disabled class="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left opacity-45">
        <History class="size-4 flex-none" />
        <span class="flex-none text-sm font-medium">Input history</span>
        <span class="min-w-0 flex-1 text-right text-xs">Ctrl+R</span>
      </button>
      <div class="my-1 border-t border-border" />
      <button type="button" role="menuitem" disabled class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left opacity-45">
        <Link2 class="mt-0.5 size-4 flex-none self-start" />
        <span class="min-w-0 grow">
          <span class="block text-sm font-medium">Prompt links</span>
          <span class="block text-xs">Share a tracked draft link or check usage</span>
        </span>
      </button>
      <div class="my-1 border-t border-border" />
      <button type="button" role="menuitem" disabled class="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left opacity-45">
        <ListTodo class="size-4 flex-none" />
        <span class="flex-none text-sm font-medium">Plan mode</span>
        <span class="min-w-0 flex-1 truncate text-right text-xs">Plan first, run after you approve</span>
        <span class="h-5 w-9 flex-none rounded-full bg-muted" aria-hidden="true" />
      </button>
      <button type="button" role="menuitem" disabled class="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left opacity-45">
        <Plug class="size-4 flex-none" />
        <span class="flex-none text-sm font-medium">Workflow</span>
        <span class="min-w-0 flex-1 truncate text-right text-xs">Needs an active session</span>
      </button>
    </div>
  </div>
</template>
