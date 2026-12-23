<script setup lang="ts">
import { computed, ref } from "vue";
import { convertSession, type ConvertOffer } from "@/api/sessions";
import { useRepositories } from "@/stores/repositories";
import { useSessions } from "@/stores/sessions";
import { useTurns } from "@/stores/turns";

/**
 * A plain chat asked to become a repository chat. Convert keeps this chat's messages and starts the
 * repository session; Not now leaves it a plain chat.
 */
const props = defineProps<{ sessionId: string; offer: ConvertOffer }>();
const repositories = useRepositories();
const sessions = useSessions();
const turns = useTurns();

const picked = ref(props.offer.repo && repositories.shown.includes(props.offer.repo) ? props.offer.repo : "");
const busy = ref(false);
const problem = ref("");
const streaming = computed(() => ["submitted", "streaming"].includes(turns.status(props.sessionId)));
const answered = computed(() => props.offer.answer ?? null);

async function answer(decline: boolean): Promise<void> {
  if (streaming.value || busy.value) return;
  if (!decline && !picked.value) {
    problem.value = "Pick a repository";
    return;
  }
  busy.value = true;
  problem.value = "";
  try {
    await convertSession(props.sessionId, {
      offer_id: props.offer.id,
      repo: decline ? undefined : picked.value,
      decline,
    });
    await sessions.refresh();
    await turns.reload(props.sessionId);
    if (!decline) await turns.send(props.sessionId, { text: "Continue the previous request in this repository chat." });
  } catch (e) {
    problem.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section data-convert :aria-label="'Convert this chat to a repository chat?'" class="rounded-lg border border-border bg-card px-3 py-2.5 text-sm">
    <div class="font-semibold">Convert this chat to a repository chat?</div>
    <p class="m-0 mt-1 text-xs text-muted-foreground">{{ offer.reason }}</p>
    <p v-if="answered" role="status" class="m-0 mt-2 text-xs font-semibold">
      {{ answered === "converted" ? `Converted to ${offer.repo}` : "Kept as a chat" }}
    </p>
    <div v-else class="mt-2 flex flex-wrap items-center gap-2">
      <select v-model="picked" aria-label="Repository" class="rounded-md border border-border bg-card px-2 py-1 text-xs">
        <option value="">Pick a repository</option>
        <option v-for="repo in repositories.shown" :key="repo" :value="repo">{{ repo }}</option>
      </select>
      <button type="button" :disabled="busy || streaming" class="rounded-md bg-primary px-3 py-1.5 text-xs font-semibold text-primary-foreground disabled:opacity-50" @click="answer(false)">Convert</button>
      <button type="button" :disabled="busy || streaming" class="rounded-md border border-border px-3 py-1.5 text-xs font-semibold disabled:opacity-50" @click="answer(true)">Not now</button>
    </div>
    <p v-if="problem" role="alert" class="m-0 mt-1.5 text-xs text-danger-foreground">{{ problem }}</p>
  </section>
</template>
