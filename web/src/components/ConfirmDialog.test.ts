import { mount, flushPromises } from "@vue/test-utils";
import ConfirmDialog from "./ConfirmDialog.vue";
import { useConfirm } from "@/composables/useConfirm";

afterEach(() => { document.body.innerHTML = ""; });

test("confirm resolves true on the confirm button", async () => {
  const w = mount(ConfirmDialog, { attachTo: document.body });
  const p = useConfirm().confirm("Revoke Jess?");
  await flushPromises();
  expect(document.body.textContent).toContain("Revoke Jess?");
  (document.body.querySelector("[data-confirm-ok]") as HTMLElement).click();
  expect(await p).toBe(true);
  w.unmount();
});
test("Cancel and Escape resolve false", async () => {
  const w = mount(ConfirmDialog, { attachTo: document.body });
  const p = useConfirm().confirm("Sure?");
  await flushPromises();
  (document.body.querySelector("[data-confirm-cancel]") as HTMLElement).click();
  expect(await p).toBe(false);
  const q = useConfirm().confirm("Again?");
  await flushPromises();
  document.body.querySelector("[role=dialog]")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  expect(await q).toBe(false);
  w.unmount();
});

test("the confirm overlay stacks above a dialog opened from it, so the prompt is not buried", async () => {
  const opener = mount(
    {
      template: `<div role="dialog" data-test="opener"><button data-test="open-confirm" @click="$emit('ask')">ask</button></div>`,
      emits: ["ask"],
    },
    { attachTo: document.body },
  );
  const w = mount(ConfirmDialog, { attachTo: document.body });
  (document.body.querySelector("[data-test=open-confirm]") as HTMLElement).click();
  const p = useConfirm().confirm("Hide weyenk/go?");
  await flushPromises();

  // Read from the class list, not getComputedStyle: jsdom has no CSS processing, so a computed z-index would
  // read "auto" and not exercise the class the fix adds. Both the overlay and the content must be raised: the
  // content sits above its own overlay only when its z-index is not below it.
  const confirmOverlay = [...document.body.querySelectorAll("[data-slot=dialog-overlay]")]
    .find((o) => o.parentElement?.querySelector("[data-confirm-ok]"))!;
  expect(confirmOverlay.className).toMatch(/z-\[60\]/);
  const confirmContent = [...document.body.querySelectorAll("[data-slot=dialog-content]")]
    .find((c) => c.querySelector("[data-confirm-ok]"))!;
  expect(confirmContent.className).toMatch(/z-\[60\]/);

  (document.body.querySelector("[data-confirm-ok]") as HTMLElement).click();
  expect(await p).toBe(true);
  w.unmount();
  opener.unmount();
});

test("a question can bring its own title and confirm label; the next one without goes back to the defaults", async () => {
  const w = mount(ConfirmDialog, { attachTo: document.body });
  const p = useConfirm().confirm("Remove Jess?", { title: "Revoke Jess?", confirmLabel: "Revoke" });
  await flushPromises();
  expect(document.body.querySelector("[role=dialog] h2")!.textContent).toBe("Revoke Jess?");
  expect(document.body.querySelector("[data-confirm-ok]")!.textContent).toBe("Revoke");
  (document.body.querySelector("[data-confirm-cancel]") as HTMLElement).click();
  expect(await p).toBe(false);

  const q = useConfirm().confirm("Sure?");
  await flushPromises();
  expect(document.body.querySelector("[role=dialog] h2")!.textContent).toBe("Are you sure?");
  expect(document.body.querySelector("[data-confirm-ok]")!.textContent).toBe("Confirm");
  (document.body.querySelector("[data-confirm-ok]") as HTMLElement).click();
  await q;
  w.unmount();
});
