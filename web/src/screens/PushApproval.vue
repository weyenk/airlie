<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRoute } from "vue-router";
import { request } from "@/api";
import { credentialToJSON, requestOptions } from "@/api/auth";
import { Button } from "@/components/ui/button";

type Push = {
  repo: string;
  branch: string;
  state: string;
  detail: { kind?: string; title?: string; commits?: string[]; files?: string[] };
};

const route = useRoute();
const detail = ref<Push | null>(null);
const note = ref("");

onMounted(async () => {
  try {
    detail.value = await request<Push>(`/v1/airlie/pushes/${route.params.id}`);
  } catch (e) {
    note.value = e instanceof Error ? e.message : "This push could not be read.";
  }
});

async function approve(): Promise<void> {
  const id = String(route.params.id);
  try {
    const options = await request<Record<string, unknown>>(`/v1/airlie/pushes/${id}/options`, { method: "POST" });
    const cred = (await navigator.credentials.get({
      publicKey: requestOptions({ ...options, challenge: String(options.challenge) }),
    })) as PublicKeyCredential;
    const done = await request<{ ok: boolean; error?: string }>(`/v1/airlie/pushes/${id}`, {
      method: "POST",
      body: { assertion: credentialToJSON(cred) },
    });
    note.value = done.ok ? "The Mac accepted this request." : done.error || "The push waits at the Mac.";
  } catch (e) {
    note.value = e instanceof Error ? e.message : "The push waits at the Mac.";
  }
}
</script>

<template>
  <main class="mx-auto flex max-w-lg flex-col gap-3 p-6">
    <h1 class="text-lg font-semibold">Approve a push</h1>
    <template v-if="detail">
      <p>Repository: {{ detail.repo }}</p>
      <p>Branch: {{ detail.branch }}</p>
      <p v-if="detail.detail.title">Title: {{ detail.detail.title }}</p>
      <p>Commits</p>
      <ul>
        <li v-for="commit in detail.detail.commits ?? []" :key="commit">{{ commit }}</li>
      </ul>
      <p>Changed files</p>
      <ul>
        <li v-for="file in detail.detail.files ?? []" :key="file">{{ file }}</li>
      </ul>
      <Button type="button" @click="approve">Sign with passkey</Button>
    </template>
    <p v-if="note" role="status">{{ note }}</p>
    <p class="text-sm text-muted-foreground">Without a passkey, this waits until you approve it on the Mac.</p>
  </main>
</template>
