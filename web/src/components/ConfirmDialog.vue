<script setup lang="ts">
import { answerConfirm, confirmState } from "@/composables/useConfirm";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

// Escape and a click outside both arrive as open=false: that is a "no"
function onOpen(open: boolean) {
  if (!open) answerConfirm(false);
}
</script>

<template>
  <Dialog :open="confirmState.open" @update:open="onOpen">
    <!-- A confirm opened from inside another dialog must stack above it: same z-50 would let the opener's
         later-teleported overlay paint over this prompt. z-60 keeps it on top without touching the opener. -->
    <DialogContent :show-close-button="false" overlay-class="z-[60]" content-class="z-[60]">
      <DialogHeader>
        <DialogTitle>{{ confirmState.title }}</DialogTitle>
        <DialogDescription>{{ confirmState.message }}</DialogDescription>
      </DialogHeader>
      <DialogFooter>
        <Button variant="outline" data-confirm-cancel @click="answerConfirm(false)">Cancel</Button>
        <Button data-confirm-ok @click="answerConfirm(true)">{{ confirmState.confirmLabel }}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
