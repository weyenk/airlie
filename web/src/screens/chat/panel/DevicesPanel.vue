<script setup lang="ts">
import { onMounted, ref } from "vue";
import { request } from "@/api";
import { Button } from "@/components/ui/button";
import { useRouter } from "vue-router";

type Device = { id: string; name: string; online: boolean };
type Approval = { id: string; session: string; tool: string; device: string; repo: string; command: string };

const devices = ref<Device[]>([]);
const approvals = ref<Approval[]>([]);
const code = ref("");
const router = useRouter();

async function reload(): Promise<void> {
  devices.value = await request<Device[]>("/v1/airlie/devices");
  approvals.value = await request<Approval[]>("/v1/airlie/chat/approvals");
}

async function pair(): Promise<void> {
  const made = await request<{ code: string }>("/v1/airlie/devices/pair", { method: "POST" });
  code.value = made.code;
}

async function answer(row: Approval, approved: boolean): Promise<void> {
  await request("/v1/airlie/chat/turn", {
    method: "POST",
    body: {
      id: row.session,
      kind: "repository",
      messages: [],
      approvals: [{ id: row.id, approved }],
    },
  });
  await router.push(`/chat/${encodeURIComponent(row.session)}`);
  await reload();
}

onMounted(() => {
  void reload().catch(() => undefined);
});
</script>

<template>
  <section aria-label="Pairing" class="flex flex-col gap-2 text-sm">
    <div class="flex items-center justify-between">
      <span class="font-semibold">Pairing</span>
      <Button size="xs" variant="link" class="h-auto p-0 text-xs" @click="pair">Pair a device</Button>
    </div>
    <p class="m-0 text-muted-foreground">Pair a computer so chats can work in its checkouts. Pairing supports a Mac today. Other devices will follow.</p>
    <p v-if="code" role="status">Pairing code: {{ code }}</p>
    <p v-for="device in devices" :key="device.id">
      {{ device.name }} · {{ device.online ? "online" : "offline" }}
    </p>
    <div v-for="row in approvals" :key="row.id" class="flex flex-col gap-0.5">
      <span>{{ row.tool }} {{ row.command }} · {{ row.repo }} · {{ row.device || "airlie" }}</span>
      <span v-if="row.tool === 'push_branch' || row.tool === 'open_pr'">
        Sign this in the chat with your passkey, or approve it on the paired device.
      </span>
      <span class="flex gap-2">
        <Button v-if="row.tool !== 'push_branch' && row.tool !== 'open_pr'" size="xs" @click="answer(row, true)">
          Approve
        </Button>
        <Button size="xs" variant="outline" @click="answer(row, false)">Deny</Button>
      </span>
    </div>
  </section>
</template>
