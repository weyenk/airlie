<script setup lang="ts">
import { useMediaQuery } from "@vueuse/core";
import { Cpu, GitBranch, PanelLeft } from "lucide-vue-next";
import { computed, watch } from "vue";
import type { ThreadRow } from "@/api/sessions";
import { Button } from "@/components/ui/button";
import { PHONE_QUERY } from "@/lib/breakpoints";
import { useChatPanel } from "@/stores/chatPanel";
import { useSessionInfo } from "@/stores/sessionInfo";
import { useTurns } from "@/stores/turns";
import ContextMeter from "./ContextMeter.vue";
import SessionStatus from "./SessionStatus.vue";

/**
 * The chat row above the thread: the button that shows the panel, the title and, for a repository chat, its repository
 * and branch; the model, the context readout and the status chip. On a phone the row keeps the button, the title and the
 * chip, with the branch, the model and the context on a line under it (the rest is in the chip's sheet).
 */
const props = defineProps<{ session: ThreadRow | null; title?: string }>();
const panel = useChatPanel();
const info = useSessionInfo();
const turns = useTurns();
const phone = useMediaQuery(PHONE_QUERY);
watch(() => props.session?.id, (id) => id && info.load(id), { immediate: true });

const shown = computed(() => (phone.value ? panel.phoneOpen : panel.desktopOpen));
const heading = computed(() => props.session?.title || props.title || "New chat");
const model = computed(() => (props.session ? info.label(props.session.id) : null));
const usage = computed(() => (props.session ? turns.usage(props.session.id) : null));
const chip = "inline-flex min-w-0 items-center gap-1 rounded-md bg-chip px-1.5 py-0.5 text-xs text-chip-foreground";
const location = computed(() => {
  const backend = props.session?.backend;
  if (!backend) return null;
  return { tart: "airlie", docker: "airlie", local: "This computer" }[backend] ?? backend;
});
const branch = computed(() => props.session?.base_ref || props.session?.branch || null);
</script>

<template>
  <header data-test="chat-header" class="border-b border-border px-3 py-1.5">
    <div class="flex items-center gap-2">
      <Button variant="ghost" size="icon-sm" :aria-label="shown ? 'Hide chats' : 'Show chats'" :aria-expanded="shown" @click="phone ? panel.togglePhone() : panel.toggleDesktop()"><PanelLeft /></Button>
      <h1 v-if="session || title" class="m-0 min-w-0 grow truncate text-sm font-semibold">{{ heading }}</h1>
      <span v-else class="grow" />
      <template v-if="session && !phone">
        <span v-if="session.repo" data-repo :class="chip">{{ session.repo }}</span>
        <span v-if="branch" data-branch :class="[chip, 'font-mono']"><GitBranch aria-hidden="true" class="size-3 flex-none" />{{ branch }}</span>
        <span v-if="location" data-location :class="chip">{{ location }}</span>
        <span v-if="model" data-model class="inline-flex items-center gap-1 text-xs text-muted-foreground"><Cpu aria-hidden="true" class="size-3 flex-none" />{{ model }}</span>
        <ContextMeter :used="usage?.used ?? null" :limit="usage?.limit ?? null" />
      </template>
      <SessionStatus v-if="session" :session="session" />
    </div>
    <div v-if="session && phone && (branch || location || model || usage)" data-phone-line class="flex min-w-0 items-center gap-2 pt-1 pl-10">
      <span v-if="branch" data-branch class="inline-flex min-w-0 items-center gap-1 truncate font-mono text-xs"><GitBranch aria-hidden="true" class="size-3 flex-none" />{{ branch }}</span>
      <span v-if="location" data-location class="truncate text-xs text-muted-foreground">{{ location }}</span>
      <span v-if="model" data-model class="flex-none text-xs text-muted-foreground">{{ model }}</span>
      <ContextMeter :used="usage?.used ?? null" :limit="usage?.limit ?? null" />
    </div>
  </header>
</template>
