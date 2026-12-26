<script setup lang="ts">
import { ref } from "vue";
import DevicesPanel from "./chat/panel/DevicesPanel.vue";
import ConnectSource from "./chat/panel/ConnectSource.vue";
import { request } from "@/api";
import { unlink } from "@/api/sources";
import { Button } from "@/components/ui/button";
import { useRepositories } from "@/stores/repositories";

const repositories = useRepositories();
const failed = ref("");
const telegramCode = ref("");

async function disconnect(source: string): Promise<void> {
  failed.value = "";
  try {
    await unlink(source);
    await repositories.reload();
  } catch (e) {
    failed.value = e instanceof Error ? e.message : String(e);
  }
}

async function linkTelegram(): Promise<void> {
  failed.value = "";
  try {
    const made = await request<{ code: string }>("/v1/auth/telegram/mine", { method: "POST" });
    telegramCode.value = made.code;
  } catch (e) {
    failed.value = e instanceof Error ? e.message : String(e);
  }
}
</script>

<template>
  <main class="mx-auto flex w-full max-w-xl flex-col gap-6 px-5 py-6">
    <h1 class="m-0 text-lg font-semibold">Settings</h1>
    <DevicesPanel />
    <section aria-label="Integrations" class="flex flex-col gap-2 text-sm">
      <h2 class="m-0 text-sm font-semibold">Integrations</h2>
      <div class="flex items-center justify-between">
        <span>Telegram</span>
        <Button size="xs" variant="link" class="h-auto p-0 text-xs" @click="linkTelegram">Link Telegram</Button>
      </div>
      <p v-if="telegramCode" role="status">Linking code: {{ telegramCode }}</p>
    </section>
    <section class="flex flex-col gap-2">
      <h2 class="m-0 text-sm font-semibold">Repositories</h2>
      <template v-for="source in repositories.view?.sources ?? []" :key="source.name">
        <ConnectSource v-if="!source.linked" :source="source" @linked="() => repositories.reload()" />
        <div v-else class="flex items-center gap-2 text-sm">
          <span>GitHub: @{{ source.login }}</span>
          <Button size="xs" variant="link" class="h-auto p-0" @click="disconnect(source.name)">Disconnect GitHub</Button>
        </div>
      </template>
      <p v-if="failed" role="alert" class="m-0 text-sm text-danger-foreground">{{ failed }}</p>
    </section>
  </main>
</template>
