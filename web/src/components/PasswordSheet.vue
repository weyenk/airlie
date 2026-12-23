<script setup lang="ts">
import { ref, watch } from "vue";
import ErrorBanner from "./ErrorBanner.vue";
import { enrollPasskey, myPassword, passkeysSupported, setMyPassword } from "@/api/auth";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

const open = defineModel<boolean>("open", { default: false });
const email = ref("");
const current = ref("");
const password = ref("");
const hasPassword = ref(false);
const busy = ref(false);
const error = ref("");
const note = ref("");
const supported = passkeysSupported();

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

async function load(): Promise<void> {
  error.value = "";
  note.value = "";
  current.value = "";
  password.value = "";
  try {
    const mine = await myPassword();
    email.value = mine.email ?? "";
    hasPassword.value = mine.has_password;
  } catch (e) {
    error.value = message(e);
  }
}

watch(open, (now) => now && void load(), { immediate: true });

async function save(): Promise<void> {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  note.value = "";
  try {
    const saved = await setMyPassword({
      email: email.value.trim(),
      password: password.value,
      ...(hasPassword.value ? { current_password: current.value } : {}),
    });
    hasPassword.value = saved.has_password;
    email.value = saved.email ?? email.value;
    current.value = "";
    password.value = "";
    note.value = "Saved. You can sign in with this email and password.";
  } catch (e) {
    error.value = message(e);
  } finally {
    busy.value = false;
  }
}

async function addPasskey(): Promise<void> {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  note.value = "";
  try {
    await enrollPasskey();
    note.value = "Passkey added.";
  } catch (e) {
    const name = (e as { name?: string })?.name;
    if (name !== "AbortError" && name !== "NotAllowedError") error.value = message(e);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <Dialog v-model:open="open">
    <DialogContent data-test="password-sheet">
      <DialogHeader>
        <DialogTitle>Email and password</DialogTitle>
        <DialogDescription>Sign in with an email and a password, a passkey, or both.</DialogDescription>
      </DialogHeader>
      <form data-password-sheet class="flex flex-col gap-2.5" @submit.prevent="save">
        <label for="account-email" class="sr-only">Email</label>
        <Input id="account-email" v-model="email" type="email" autocomplete="username" placeholder="Email" class="h-10" />
        <template v-if="hasPassword">
          <label for="account-current" class="sr-only">Current password</label>
          <Input id="account-current" v-model="current" type="password" autocomplete="current-password" placeholder="Current password" class="h-10" />
        </template>
        <label for="account-password" class="sr-only">New password</label>
        <Input id="account-password" v-model="password" type="password" autocomplete="new-password" placeholder="New password" class="h-10" />
        <Button type="submit" :disabled="busy || !email.trim() || !password || (hasPassword && !current)">
          {{ hasPassword ? "Change password" : "Set password" }}
        </Button>
      </form>
      <Button v-if="supported" data-enroll-passkey variant="outline" :disabled="busy" @click="addPasskey">Add a passkey</Button>
      <ErrorBanner v-if="error" :error="error" />
      <p v-if="note" role="status" class="m-0 text-sm text-muted-foreground">{{ note }}</p>
    </DialogContent>
  </Dialog>
</template>
