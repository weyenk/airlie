<script setup lang="ts">
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import { MessageSquarePlus, SlidersHorizontal, Workflow, X } from "lucide-vue-next";
import { groupChats } from "./groups";
import PanelChatRow from "./PanelChatRow.vue";
import ConnectSource from "./ConnectSource.vue";
import ErrorBanner from "@/components/ErrorBanner.vue";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/composables/useConfirm";
import { useChatStore } from "@/stores/chat";
import { useRepositories } from "@/stores/repositories";
import { unlink } from "@/api/sources";
import { LEGACY, useSessions } from "@/stores/sessions";

const props = defineProps<{ currentId: string | null }>();
const emit = defineEmits<{ pick: [id: string]; close: [] }>();

const router = useRouter();
const sessions = useSessions();
const repositories = useRepositories();
const chat = useChatStore();
const failed = ref<Error | undefined>();

const groups = computed(() => groupChats(sessions.rows));
const error = computed(() => failed.value ?? sessions.error ?? repositories.error);

function pick(id: string): void {
  void router.push(`/chat/${encodeURIComponent(id)}`);
  emit("pick", id);
}

function newChat(): void {
  void router.push("/new");
  emit("pick", "new");
}

const flat = computed(() => groups.value.flatMap((g) => g.chats));

async function remove(id: string): Promise<void> {
  const row = sessions.rows.find((r) => r.id === id);
  const ok = await useConfirm().confirm(`Delete "${row?.title || "New chat"}"? Its messages and its VM branch go with it.`, {
    title: "Delete this chat?",
    confirmLabel: "Delete",
  });
  if (!ok) return;
  failed.value = undefined;
  const order = flat.value.map((r) => r.id);
  const next = order[order.indexOf(id) + 1] ?? order[order.indexOf(id) - 1];
  try {
    await sessions.remove(id);
  } catch (e) {
    failed.value = e instanceof Error ? e : new Error(String(e));
    return;
  }
  if (id === props.currentId) void router.push(next ? `/chat/${encodeURIComponent(next)}` : "/");
}

async function pinWorktree(id: string, pinned: boolean): Promise<void> {
  failed.value = undefined;
  try {
    await sessions.pinWorktree(id, pinned);
  } catch (e) {
    failed.value = e instanceof Error ? e : new Error(String(e));
  }
}

async function pinChat(id: string, pinned: boolean): Promise<void> {
  failed.value = undefined;
  try {
    await sessions.pinChat(id, pinned);
  } catch (e) {
    failed.value = e instanceof Error ? e : new Error(String(e));
  }
}

function retry(): void {
  failed.value = undefined;
  void sessions.refresh();
  void repositories.reload();
}

async function disconnect(source: string): Promise<void> {
  failed.value = undefined;
  try {
    await unlink(source);
    await repositories.reload();
  } catch (e) {
    failed.value = e instanceof Error ? e : new Error(String(e));
  }
}
</script>

<template>
  <aside aria-label="Chats" class="flex h-full w-full flex-col gap-0.5 overflow-hidden bg-background p-2.5">
    <div class="flex shrink-0 items-center gap-2 px-1.5 pb-2">
      <h2 class="grow text-[15px] font-bold">Chats</h2>
      <Button variant="ghost" size="icon-xs" aria-label="Close the panel" class="max-[640px]:hidden" @click="emit('close')"><X /></Button>
    </div>

    <div class="flex shrink-0 flex-col gap-0.5 px-1">
      <Button variant="ghost" class="justify-start gap-2" aria-label="New chat" @click="newChat">
        <MessageSquarePlus class="size-4" />New Chat
      </Button>
      <Button variant="ghost" class="justify-start gap-2" disabled aria-label="Automations">
        <Workflow class="size-4" />Automations <span class="ml-auto text-xs text-muted-foreground">Soon</span>
      </Button>
      <Button variant="ghost" class="justify-start gap-2" disabled aria-label="Customize">
        <SlidersHorizontal class="size-4" />Customize <span class="ml-auto text-xs text-muted-foreground">Soon</span>
      </Button>
    </div>

    <div v-if="error" class="flex shrink-0 flex-col gap-1.5 px-1.5">
      <ErrorBanner :error="error" />
      <Button size="sm" variant="outline" @click="retry">Retry</Button>
    </div>
    <p
      v-if="!sessions.loaded && !sessions.error"
      role="status"
      class="shrink-0 px-2 py-3 text-[13px] text-muted-foreground"
    >
      Loading chats
    </p>

    <div class="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto">
      <template v-if="sessions.loaded">
        <section v-for="g in groups" :key="g.name" :aria-label="g.name" class="flex flex-col gap-0.5">
          <h3 class="px-2 pt-3 text-[11px] font-bold tracking-wider text-muted-foreground uppercase">{{ g.name }}</h3>
          <PanelChatRow
            v-for="s in g.chats"
            :key="s.id"
            :session="s"
            :current="s.id === currentId"
            @pick="pick(s.id)"
            @remove="remove(s.id)"
            @pin="pinWorktree"
            @pin-chat="pinChat"
          />
        </section>
        <button
          v-if="chat.thread.length"
          type="button"
          data-test="legacy-row"
          :aria-current="currentId === LEGACY ? 'page' : undefined"
          :class="['rounded-md px-2 py-1.5 text-left text-[13px] hover:bg-muted', currentId === LEGACY ? 'bg-muted font-semibold' : '']"
          @click="pick(LEGACY)"
        >
          Legacy chat
        </button>
      </template>
    </div>

    <footer
      v-if="repositories.loaded"
      data-test="github-footer"
      class="mt-auto shrink-0 border-t border-border pt-2"
    >
      <template v-for="source in repositories.view?.sources ?? []" :key="`source-${source.name}`">
        <ConnectSource v-if="!source.linked" :source="source" @linked="() => undefined" />
        <section v-else :aria-label="source.title" class="flex flex-col gap-0.5">
          <div class="flex flex-wrap items-center gap-x-2 gap-y-1 px-2 text-xs text-muted-foreground">
            <span>GitHub: @{{ source.login }}</span>
            <span aria-hidden="true">·</span>
            <Button size="xs" variant="link" class="h-auto p-0 text-xs" @click="disconnect(source.name)">Disconnect GitHub</Button>
          </div>
          <p v-if="source.error" role="status" class="px-2 text-xs text-muted-foreground">{{ source.error }}</p>
        </section>
      </template>
    </footer>
  </aside>
</template>
