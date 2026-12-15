<script setup lang="ts">
defineProps<{ agents: string[]; active: number }>();
const emit = defineEmits<{ choose: [agent: string] }>();
</script>

<template>
  <div
    data-test="agent-menu"
    class="absolute inset-x-[66px] bottom-[62px] z-10 overflow-hidden rounded-xl border border-border bg-card shadow-pop max-[640px]:inset-x-3"
  >
    <div v-if="!agents.length" data-empty class="px-3.5 py-2 text-muted-foreground">No agent matches</div>
    <div v-else role="listbox" aria-label="Agents">
      <div
        v-for="(a, i) in agents"
        :key="a"
        role="option"
        :aria-selected="i === active ? 'true' : 'false'"
        :class="['cursor-pointer border-b border-border px-3.5 py-2 last:border-b-0', i === active ? 'bg-muted' : '']"
        @mousedown.prevent="emit('choose', a)"
      >
        <strong class="font-mono font-semibold">@{{ a }}</strong>
        <div class="mt-0.5 text-xs text-muted-foreground">route the question to {{ a }}</div>
      </div>
    </div>
  </div>
</template>