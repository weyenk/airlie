<script setup lang="ts">
import { computed, ref } from "vue";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { useConfirm } from "@/composables/useConfirm";
import { useRepositories } from "@/stores/repositories";

const props = defineProps<{ open: boolean; source: string }>();
const emit = defineEmits<{ close: [] }>();

const repositories = useRepositories();
const failed = ref<string>();
const query = ref("");
const filter = ref<"all" | "visible" | "hidden">("all");
const busy = ref<Set<string>>(new Set());

type Row = { repo: string; source: string; private: boolean; hidden: boolean; local?: boolean };

const rows = computed<Row[]>(() => [
  ...repositories.all,
  ...(repositories.view?.extras ?? []).map((repo) => ({
    repo,
    source: props.source,
    private: false,
    hidden: repositories.hidden.has(repo.toLowerCase()),
    local: true,
  })),
]);

const visibleCount = computed(() => rows.value.filter((r) => !r.hidden).length);

const filtered = computed(() => {
  const q = query.value.trim().toLowerCase();
  return rows.value.filter((r) => {
    if (q && !r.repo.toLowerCase().includes(q)) return false;
    if (filter.value === "visible") return !r.hidden;
    if (filter.value === "hidden") return r.hidden;
    return true;
  });
});

async function toggle(row: { repo: string; source: string; hidden: boolean }, show: boolean): Promise<void> {
  if (busy.value.has(row.repo)) return;
  if (!show) {
    const ok = await useConfirm().confirm(
      "It stays connected to GitHub and its chats stay on disk; they come back if you restore it.",
      { title: `Hide ${row.repo}?`, confirmLabel: "Hide repository" },
    );
    if (!ok) return;
  }
  busy.value.add(row.repo);
  failed.value = undefined;
  try {
    await repositories.setHidden(row.source, row.repo, !show);
  } catch (e) {
    failed.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value.delete(row.repo);
  }
}

function onOpenChange(open: boolean): void {
  if (!open) emit("close");
}
</script>

<template>
  <Dialog :open="props.open" @update:open="onOpenChange">
    <DialogContent class="sm:max-w-[640px]" data-test="manage-repos-dialog">
      <DialogHeader>
        <DialogTitle>Manage repositories</DialogTitle>
        <DialogDescription>
          Hidden repositories stay connected to GitHub and keep their chats; they just leave the panel until
          you bring them back.
        </DialogDescription>
      </DialogHeader>

      <div class="flex items-center gap-2">
        <Input v-model="query" placeholder="Search repositories…" aria-label="Search repositories" class="h-8" />
        <select
          v-model="filter"
          aria-label="Filter repositories"
          class="h-8 rounded-md border border-input bg-transparent px-2 text-sm"
        >
          <option value="all">All ({{ rows.length }})</option>
          <option value="visible">Visible ({{ visibleCount }})</option>
          <option value="hidden">Hidden ({{ rows.length - visibleCount }})</option>
        </select>
      </div>

      <p v-if="failed" role="alert" class="text-sm text-danger-foreground">{{ failed }}</p>

      <div class="max-h-[50vh] overflow-y-auto" role="list" aria-label="Repositories">
        <p v-if="!filtered.length" class="py-6 text-center text-sm text-muted-foreground">
          No repositories match.
        </p>
        <div
          v-for="row in filtered"
          :key="row.repo"
          role="listitem"
          :class="['flex items-center gap-3 border-b border-border py-2.5 last:border-b-0', row.hidden ? 'opacity-60' : '']"
          :data-repo="row.repo"
        >
          <div class="min-w-0 grow">
            <p :class="['truncate text-sm font-medium', row.hidden ? 'line-through' : '']">{{ row.repo }}</p>
            <p class="text-xs text-muted-foreground">{{ row.local ? "Local checkout" : row.private ? "Private" : "Public" }}</p>
          </div>
          <Badge :variant="row.hidden ? 'destructive' : 'secondary'" class="shrink-0">
            {{ row.hidden ? "Hidden" : "Visible" }}
          </Badge>
          <button
            type="button"
            role="switch"
            :aria-label="`${row.hidden ? 'Show' : 'Hide'} ${row.repo}`"
            :aria-checked="!row.hidden"
            :disabled="busy.has(row.repo)"
            :class="['inline-flex h-5 w-9 shrink-0 items-center rounded-full p-0.5 transition-colors disabled:opacity-60', !row.hidden ? 'bg-primary' : 'bg-track']"
            @click="toggle(row, row.hidden)"
          >
            <span :class="['size-4 rounded-full bg-card shadow transition-transform', !row.hidden ? 'translate-x-4' : 'translate-x-0']" />
          </button>
        </div>
      </div>

      <DialogFooter>
        <Button variant="outline" @click="emit('close')">Done</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>