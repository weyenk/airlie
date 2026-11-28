<script setup lang="ts">
import { parse as parseYaml } from "yaml";
import { computed, ref, watch } from "vue";
import type { Catalog, CheckDef } from "@/api/workflow_defs";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import CatalogPicker from "./CatalogPicker.vue";
import { formatSentence, outputSpecs, specValue } from "./fields";
import { NODE_KINDS, inputsOf, readable, renameNode, renameOutput } from "./graph";
import type { GNode, Graph, NodeSpec, OutputSpec } from "./graph";
import InputsEditor from "./InputsEditor.vue";
import OutputsEditor from "./OutputsEditor.vue";
import { kindLabel } from "./palette_types";
import { promptFieldsOf } from "./promptFile";
import PromptFileDialog from "./PromptFileDialog.vue";
import PromptText from "./PromptText.vue";

defineOptions({ name: "AirlieBuilderNodeModal" });

/** A box's fields, in a dialog that takes most of the window (a bottom sheet on a phone): the fields its type reads,
 * each fed by the catalog and the graph. Live edit: every committed change (a text on blur, a select or a box at
 * once) hands up the box's whole new fields, and the graph, through `update`, stays the one source of truth; the
 * modal holds no copy to apply later. An output's new name is asked for as `renameOutput`, after the graph has
 * said it can be made (a reader through a prompt file refuses it, and the modal says which). Every change carries
 * the id of the box it is for, so a change that lands while the modal closes still finds its box; closing (Done,
 * Escape, a click outside) first commits the field being typed in. */
const props = defineProps<{ open: boolean; node: GNode; graph: Graph; catalog: Catalog; prompts: Record<string, string>; bundles: string[] }>();
const emit = defineEmits<{
  "update:open": [open: boolean];
  update: [spec: NodeSpec, id: string];
  rename: [to: string, id: string];
  renameOutput: [old: string, to: string, id: string];
  remove: [id: string];
  createPrompt: [id: string, text: string];
  /** Open the bundle this box runs, in place (its canvas is held for the breadcrumb back). */
  openBundle: [workflow: string];
}>();

const spec = computed(() => props.node.spec);
const kind = computed(() => props.node.kind);
const isMeeting = computed(() => kind.value === "ROUND_ROBIN");
const isSupervisor = computed(() => kind.value === "SUPERVISOR_WORKERS");
const isKin = computed(() => kind.value === "K_INDEPENDENT_TEAMS");
const isBundleBox = computed(() => kind.value === "WORK" && text(spec.value.workflow) !== "");
/** A WORK box shows its run panel while it runs a command, and while it holds no prompt of either kind at all: the
 * box the palette adds (`defaults` seeds it with a blank `run`, so a command has somewhere to be written). A box
 * whose run was traded away is not one of these — the trade hands up `prompt: ""`, and a blank text is a brief not
 * written yet rather than a command not written yet, so the prompt panel keeps it until one is. */
const isRunBox = computed(() => kind.value === "WORK" && !isBundleBox.value && (typeof spec.value.run === "string" || (!text(spec.value.prompt) && !text(spec.value.prompt_id) && !("prompt" in spec.value || "prompt_id" in spec.value))));
const isPromptBox = computed(() => kind.value === "WORK" && !isBundleBox.value && !isRunBox.value);
const hasTurn = computed(() => typeof spec.value.turn === "string");
const type = kind;
const text = (v: unknown): string => (typeof v === "string" ? v : typeof v === "number" ? String(v) : "");
const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const valueOf = (e: Event) => (e.target as HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement).value;
/** A select's options: the given ones, and the box's own value when they lack it (so it still shows). */
const options = (ids: readonly string[], current: unknown) => {
  const c = text(current);
  return c && !ids.includes(c) ? [c, ...ids] : [...ids];
};

/** The box's fields with `key` set to `value`, or without it when `value` is undefined. */
function set(key: string, value: unknown) {
  const next: NodeSpec = { ...spec.value };
  if (value === undefined) delete next[key];
  else next[key] = value;
  emitUpdate(next);
}
const emitUpdate = (next: NodeSpec) => emit("update", next, props.node.id);
/** A text's new value: an empty one removes the key (the YAML holds no `prompt: ''`). */
const setTextValue = (key: string, t: string) => set(key, t.trim() ? t : undefined);
const setText = (key: string, e: Event) => set(key, valueOf(e).trim() || undefined);

/** Why the last box name was refused (taken, empty), said by the name; the graph is asked first. */
const nameRefusal = ref<string | null>(null);
function rename(e: Event) {
  const input = e.target as HTMLInputElement;
  const to = input.value.trim();
  input.value = props.node.id; // the box, handed back renamed, shows the new name
  if (to === props.node.id) {
    nameRefusal.value = null;
    return;
  }
  try {
    renameNode(props.graph, props.node.id, to);
  } catch (err) {
    nameRefusal.value = `${to || "An empty name"} cannot be used: ${err instanceof Error ? err.message : String(err)}`;
    return;
  }
  nameRefusal.value = null;
  emit("rename", to, props.node.id);
}

// inputs: what the box may read (the workflow's inputs, the other boxes' outputs), and anything it reads already
const inputs = computed(() => inputsOf(spec.value));
const readableNames = computed(() => [...new Set([...readable(props.graph, props.node.id), ...inputs.value, ...(isMeeting.value ? (meeting.value?.inputs ?? []) : [])])]);

/** The boxes upstream of this one: those that reach it along forward lines (a loop line goes back, not down). */
const upstream = computed(() => {
  const seen = new Set<string>();
  const todo = [props.node.id];
  while (todo.length) {
    const at = todo.pop()!;
    for (const e of props.graph.edges) {
      if (e.to !== at || e.loop || seen.has(e.from)) continue;
      seen.add(e.from);
      todo.push(e.from);
    }
  }
  seen.delete(props.node.id);
  return seen;
});

// what the boxes upstream write, by name: the producer and its format
const written = computed(() => {
  const out = new Map<string, { node: GNode; format: string }[]>();
  for (const n of props.graph.nodes) {
    if (!upstream.value.has(n.id)) continue;
    for (const [name, o] of Object.entries(outputSpecs(n.spec.outputs))) out.set(name, [...(out.get(name) ?? []), { node: n, format: o.format }]);
  }
  return out;
});
/** Who writes a readable name that reaches the box along a line: the workflow for one of its inputs, the boxes
 * upstream for another's output. A box further down that happens to write the same name is not a producer here — it
 * hands nothing over, so the row must not refuse to drop that name. */
const readableRows = computed(() =>
  readableNames.value.map((name) => ({
    name,
    producers: props.graph.inputs.includes(name) ? ["the workflow"] : (written.value.get(name) ?? []).map((w) => w.node.id),
  })),
);

// role: one for a model box; a supervisor and a worker for a team; a meeting's are the protocol's
const role = computed(() => (typeof spec.value.role === "string" ? spec.value.role : ""));
const teamRole = computed(() =>
  isRecord(spec.value.role)
    ? (spec.value.role as Record<string, string>)
    : { supervisor: text(spec.value.supervisor), worker: text(spec.value.worker) },
);
function setTeamRole(seat: "supervisor" | "worker", value: string) {
  if (isRecord(spec.value.role)) {
    set("role", { ...teamRole.value, [seat]: value });
    return;
  }
  set(seat, value);
}
// a meeting: the protocol's seats and inputs are fixed (listed, never taken off); the box may read more
const meeting = computed(() => props.catalog.meetings[0] ?? null);
const meetingRoles = computed(() => {
  if (Array.isArray(spec.value.roles)) return spec.value.roles.filter((r): r is string => typeof r === "string");
  if (Array.isArray(spec.value.role)) return spec.value.role.filter((r): r is string => typeof r === "string");
  return [];
});
const roleChoices = computed(() => [...new Set([...(meeting.value?.roles ?? []), ...meetingRoles.value])]);
const fixedRole = (r: string) => (meeting.value?.roles ?? []).includes(r);
/** The protocol's inputs the box must keep listed. One stable array: a fresh one per render would rebuild the
 * inputs editor's rows (and drop a row being typed) on every patch. */
const protocolInputs = computed(() => (isMeeting.value ? (meeting.value?.inputs ?? []) : []));

/** The protocol's roles and inputs the box does not list. */
const unseated = computed(() => {
  const m = meeting.value;
  if (!m) return [];
  return [...m.roles.filter((r) => !meetingRoles.value.includes(r)), ...m.inputs.filter((i) => !inputs.value.includes(i))];
});
/** Add the protocol's missing roles and inputs, after what the box lists (nothing it lists goes). */
function seat() {
  const m = meeting.value;
  if (!m) return;
  const roles = [...meetingRoles.value, ...m.roles.filter((r) => !meetingRoles.value.includes(r))];
  emitUpdate({ ...spec.value, roles, inputs: [...inputs.value, ...m.inputs.filter((i) => !inputs.value.includes(i))] });
}
function toggleRole(r: string, on: boolean) {
  const next = on ? [...meetingRoles.value.filter((x) => x !== r), r] : meetingRoles.value.filter((x) => x !== r);
  if (Array.isArray(spec.value.roles) || !Array.isArray(spec.value.role)) set("roles", next);
  else set("role", next);
}

// session: a session output upstream that a box of this box's role wrote
const sessions = computed(() =>
  [...written.value.entries()].flatMap(([name, ws]) => ws.filter((w) => w.format === "session").map((w) => ({ name, role: typeof w.node.spec.role === "string" ? w.node.spec.role : "" }))),
);
const sessionChoices = computed(() => [...new Set(sessions.value.filter((s) => role.value && s.role === role.value).map((s) => s.name))]);
const sessionReason = computed(() => {
  if (sessionChoices.value.length) return null;
  if (!role.value) return "Pick a role first: a session continues only between boxes of the same role.";
  if (!sessions.value.length) return "No box upstream writes a session.";
  return `No session here was written by a ${role.value} box: a session continues only between boxes of the same role.`;
});
const showSession = computed(
  () => isMeeting.value || (isPromptBox.value && (hasTurn.value || text(spec.value.session) || role.value !== "")),
);

// prompt: the text itself, or a prompt file (prompt:<id>) of the hub's or the draft's
const PROMPT_FILE = "prompt:";
const NEW = "__new__";
const prompt = computed(() =>
  typeof spec.value.prompt_id === "string" && spec.value.prompt_id ? `prompt:${text(spec.value.prompt_id)}` : text(spec.value.prompt),
);
const fileMode = ref(false);
// a run box that picked the prompt file: answered once by the watcher below, whose immediate first run must not
// read it before usePromptFile exists
let takeFile = false;
const refusal = ref<string | null>(null);
// another box: its prompt's own mode, and no refusal said of the last one
watch(
  () => [props.node.id, spec.value.prompt_id, spec.value.prompt],
  () => {
    refusal.value = null;
    nameRefusal.value = null;
    // the box's own prompt says whether it is a file; the picker a run box asked for rides along with its trade,
    // since the empty text handed back reads as no file
    if (takeFile) fileMode.value = true;
    else fileMode.value = text(spec.value.prompt_id) !== "" || prompt.value.startsWith(PROMPT_FILE);
  },
  { immediate: true },
);
const promptFiles = computed(() => [...new Set([...props.catalog.prompt_files, ...Object.keys(props.prompts)])].map((id) => `${PROMPT_FILE}${id}`));
const dialog = ref(false);
function pickPromptFile(e: Event) {
  takeFile = false;
  const select = e.target as HTMLSelectElement;
  if (select.value === NEW) {
    select.value = prompt.value.startsWith(PROMPT_FILE) ? prompt.value : "";
    dialog.value = true;
    return;
  }
  if (select.value.startsWith(PROMPT_FILE)) {
    const id = select.value.slice(PROMPT_FILE.length);
    const next: NodeSpec = { ...spec.value, prompt_id: id };
    delete next.prompt;
    emitUpdate(next);
    return;
  }
  const next: NodeSpec = { ...spec.value, prompt: select.value || undefined };
  delete next.prompt_id;
  emitUpdate(next);
}
/** Back to a text: the file stays named until the text is written (an empty area changes nothing). A run box's
 * trade cleared the flag first — that empty text is the picker's own asking, not a file's. */
function writeHere() {
  takeFile = false;
  fileMode.value = false;
}
/** A run box taking a prompt: the run goes (a WORK node has exactly one of prompt / prompt file / run), the text
 * area is the box's fields from the next change on. */
function usePromptHere() {
  takeFile = false;
  const next: NodeSpec = { ...spec.value, prompt: "" };
  delete next.run;
  delete next.prompt_id;
  fileMode.value = false;
  emitUpdate(next);
}
/** A run box taking a prompt file: the same trade, and the picker opens on the spot — a box cannot both run a
 * command and ask a model, so the trade is said where the choice is made rather than by a picker with nothing
 * in it. The flag lives until a pick, a write, or a new box: the empty prompt the trade hands back reads as no
 * file, and the watcher below rebuilds the mode from the fields on every change. */
function usePromptFile() {
  takeFile = true;
  const next: NodeSpec = { ...spec.value, prompt: "" };
  delete next.run;
  delete next.prompt_id;
  fileMode.value = true;
  emitUpdate(next);
}
function created(id: string, body: string) {
  emit("createPrompt", id, body);
  const next: NodeSpec = { ...spec.value, prompt_id: id };
  delete next.prompt;
  emitUpdate(next);
}
const promptText = computed(() => (prompt.value.startsWith(PROMPT_FILE) ? "" : prompt.value));
const promptFields = computed(() => [...new Set([...inputs.value, "feedback"])]);
/** The first fielded output's reply sentence, offered to the prompt (never added on its own). */
const sentence = computed(() => {
  const fielded = Object.values(outputSpecs(spec.value.outputs)).find((o) => o.format === "json" && o.fields && Object.keys(o.fields).length);
  return fielded?.fields ? formatSentence(fielded.fields) : null;
});
function insertFormat() {
  if (!sentence.value) return;
  const now = promptText.value.trimEnd();
  set("prompt", now ? `${now}\n\n${sentence.value}` : sentence.value);
}

// outputs: a rename goes through the graph, which may refuse it
const outputs = computed(() => outputSpecs(spec.value.outputs));
function setOutputs(next: Record<string, OutputSpec>) {
  set("outputs", Object.fromEntries(Object.entries(next).map(([k, o]) => [k, specValue(o)])));
}
function renameOut(old: string, to: string) {
  let done: Graph | { refused: string[] };
  try {
    done = renameOutput(props.graph, props.node.id, old, to, promptFieldsOf(props.prompts));
  } catch (e) {
    refusal.value = e instanceof Error ? e.message : String(e);
    return;
  }
  if ("refused" in done) {
    refusal.value = `${old} cannot be renamed here: ${done.refused.join(", ")} ${done.refused.length === 1 ? "reads" : "read"} it through a prompt file. Change that prompt first.`;
    return;
  }
  refusal.value = null;
  emit("renameOutput", old, to, props.node.id);
}

const runMatchesCheck = (run: string, checkName: string) =>
  run === checkName || run.replaceAll(" ", ".") === checkName || checkName.replaceAll(".", " ") === run;
// check and gate: the catalog's check, its args, and the inputs it declares that the box lacks
const check = computed(() => props.catalog.checks.find((c) => runMatchesCheck(text(spec.value.run), c.name)) ?? null);
/** A check picked: the one set already changes nothing. Another keeps the outputs it still offers as the box
 * declares them (fields and all), adds the ones it offers that the box lacks, and drops the rest; every arg stays
 * (one the check does not declare is marked so by its field). */
function pick(c: CheckDef) {
  if (runMatchesCheck(text(spec.value.run), c.name)) return;
  const next: NodeSpec = { ...spec.value, run: c.name };
  const had = isRecord(spec.value.outputs) ? spec.value.outputs : {};
  next.outputs = Object.fromEntries(
    c.outputs.map((o) => [o, Object.hasOwn(had, o) ? had[o] : specValue({ format: c.formats[o] ?? "text", ...(c.transient.includes(o) ? { transient: true } : {}) })]),
  );
  emitUpdate(next);
}
const missing = computed(() => (check.value ? check.value.inputs.filter((i) => !inputs.value.includes(i)) : []));
const addInput = (name: string) => set("inputs", [...inputs.value, name]);
const args = computed(() => (isRecord(spec.value.args) ? spec.value.args : {}));
const argNames = computed(() => [...new Set([...(check.value?.args ?? []), ...Object.keys(args.value)])]);
const argText = (v: unknown) => (v === undefined ? "" : typeof v === "string" ? v : JSON.stringify(v));
function setArg(name: string, e: Event) {
  const raw = valueOf(e).trim();
  const next = { ...args.value };
  if (!raw) delete next[name];
  else {
    let value: unknown = raw;
    try {
      value = parseYaml(raw);
    } catch {
      // not YAML: the text itself
    }
    next[name] = value;
  }
  set("args", Object.keys(next).length ? next : undefined);
}

// bundle: the workflow it runs, the list input it runs once per item of, and the bundle's own ports
const listInputs = computed(() => inputs.value.filter((i) => (written.value.get(i) ?? []).some((w) => w.format === "list")));
const ports = computed(() => (props.graph.bundles ?? {})[text(spec.value.workflow)] ?? null);

// the rest
function setSteps(e: Event) {
  const v = valueOf(e).trim();
  set("steps", v === "" ? undefined : /^\d+$/.test(v) ? Number(v) : v);
}
function setTools(e: Event) {
  const tools = valueOf(e).split(/[,\s]+/).filter(Boolean);
  set("tools", tools.length ? tools : undefined);
}
function setWorkers(e: Event) {
  const v = valueOf(e).trim();
  // at least one worker (the validator's floor): 0 or less clears the cap
  set("workers", /^\d+$/.test(v) && Number(v) >= 1 ? Number(v) : undefined);
}
const events = computed(() => (isRecord(spec.value.events) ? spec.value.events : {}));
function setEvent(outcome: "done" | "failed", e: Event) {
  const next = { ...events.value };
  const v = valueOf(e).trim();
  if (v) next[outcome] = v;
  else delete next[outcome];
  set("events", Object.keys(next).length ? next : undefined);
}

/** Close, once the field being typed in has committed (a blur's change never comes once it is gone). Fields text
 * that does not read keeps the modal open, the error said by the field, so it is never dropped unsaid. */
const form = ref<HTMLFormElement | null>(null);
const outputsEditor = ref<InstanceType<typeof OutputsEditor> | null>(null);
const inputsEditor = ref<InstanceType<typeof InputsEditor> | null>(null);
function close() {
  const el = document.activeElement;
  const typing = el instanceof HTMLTextAreaElement || (el instanceof HTMLInputElement && el.type !== "checkbox");
  if (typing && form.value?.contains(el)) el.dispatchEvent(new Event("change"));
  if (inputsEditor.value?.held()) return;
  if (outputsEditor.value?.held()) return;
  emit("update:open", false);
}

/** Phone first: a sheet pinned to the bottom edge; from `sm` (640px) up, centred and most of the window. */
const SHEET = [
  "flex flex-col gap-3 overflow-hidden p-4",
  "top-auto bottom-0 left-0 h-[92dvh] w-full max-w-full translate-x-0 translate-y-0 rounded-t-xl rounded-b-none",
  "sm:top-[50%] sm:bottom-auto sm:left-[50%] sm:h-[min(92dvh,860px)] sm:max-w-[min(96vw,1100px)] sm:translate-x-[-50%] sm:translate-y-[-50%] sm:rounded-lg sm:p-6",
].join(" ");
const control = "h-8 w-full min-w-0 rounded-md border border-input bg-background px-2 text-[13px] outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60";
const label = "text-muted-foreground";
</script>

<template>
  <Dialog :open="open" @update:open="(v) => (v ? emit('update:open', true) : close())">
    <DialogContent data-node-modal :class="SHEET">
      <form ref="form" data-node-form class="flex min-h-0 flex-1 flex-col gap-3 text-[13px]" @submit.prevent>
        <div class="flex items-center gap-2 pr-8">
          <DialogTitle class="sr-only">Edit the box {{ node.id }}</DialogTitle>
          <input :value="node.id" data-input="id" aria-label="Box name" :class="[control, 'max-w-xs font-mono font-semibold']" @change="rename" />
          <span data-node-kind class="flex-none rounded-full bg-chip px-2 py-px text-xs font-semibold text-chip-foreground">{{ kindLabel(node.kind) }}</span>
          <DialogDescription class="truncate text-xs text-muted-foreground max-sm:sr-only">Changes apply as you make them.</DialogDescription>
        </div>
        <p v-if="nameRefusal" data-rename-refused="box" role="alert" class="-mt-1 text-xs text-danger-foreground">{{ nameRefusal }}</p>

        <div class="grid min-h-0 flex-1 gap-4 overflow-y-auto sm:grid-cols-[minmax(0,1fr)_320px] sm:overflow-hidden">
          <!-- the main column: the prompt (model boxes), the catalog (checks and gates), the bundle -->
          <section class="flex min-h-0 flex-col gap-3">
            <template v-if="isPromptBox || isMeeting || isSupervisor || isKin">
              <div v-if="fileMode" data-form-field="prompt" class="flex flex-col gap-1">
                <span :class="label">prompt (a prompt file)</span>
                <select data-input="prompt-file" :value="prompt.startsWith('prompt:') ? prompt : ''" :class="control" @change="pickPromptFile">
                  <option value="">pick a prompt file</option>
                  <option v-for="p in options(promptFiles, prompt.startsWith('prompt:') ? prompt : '')" :key="p" :value="p">{{ p }}</option>
                  <option :value="NEW">New prompt file…</option>
                </select>
                <Button type="button" size="xs" variant="ghost" data-prompt-write class="self-start" @click="writeHere">Write the prompt here instead</Button>
              </div>
              <PromptText
                v-else
                field="prompt"
                label="prompt"
                :value="promptText"
                :names="inputs"
                grow
                :placeholder="isRunBox ? 'What the box is asked, now that it runs nothing; {name} reads one of its inputs' : 'What the box is asked; {name} reads one of its inputs'"
                @commit="(t) => setTextValue('prompt', t)"
              >
                <template #actions>
                  <Button v-if="sentence" type="button" size="xs" variant="outline" data-insert-format title="Add the sentence that says how to reply with the output's fields" @click="insertFormat">Add the reply format</Button>
                  <Button type="button" size="xs" variant="ghost" data-prompt-use-file @click="fileMode = true">Use a prompt file…</Button>
                </template>
              </PromptText>
              <PromptText
                v-if="hasTurn || (isPromptBox && sessionChoices.length)"
                field="turn"
                label="turn (optional)"
                :value="text(spec.turn)"
                :names="inputs"
                @commit="(t) => setTextValue('turn', t)"
              />
              <PromptText v-if="isSupervisor || isKin" field="worker" label="worker (each worker's brief)" :value="text(spec.worker)" :names="[...inputs, 'assignment']" @commit="(t) => setTextValue('worker', t)" />
            </template>

            <template v-else-if="isRunBox">
              <!-- a run box asks nothing, so its prompt is off: the same two ways a model box has of carrying one,
                   each trading the run away (a WORK node has exactly one of prompt / prompt file / run) -->
              <div data-form-field="run" class="flex flex-col gap-1">
                <span :class="label">{{ catalog.checks.length ? "run (a check from the catalog)" : "run (shell command)" }}</span>
                <template v-if="catalog.checks.length">
                  <p v-if="text(spec.run) && !check" data-run-unknown class="text-xs text-danger-foreground">{{ text(spec.run) }} is not in the catalog.</p>
                  <CatalogPicker :checks="catalog.checks" :value="text(spec.run)" @pick="pick" />
                </template>
                <input
                  v-else
                  data-input="run"
                  type="text"
                  :value="text(spec.run)"
                  :class="control"
                  placeholder="true"
                  @change="set('run', valueOf($event) || undefined)"
                />
              </div>
              <div data-form-field="prompt" class="flex flex-col gap-1">
                <span :class="label">prompt, or a prompt file (a run box needs none: it asks nothing)</span>
                <div class="flex flex-wrap gap-1.5">
                  <Button type="button" size="xs" variant="outline" data-prompt-write-here @click="usePromptHere">Write a prompt here</Button>
                  <Button type="button" size="xs" variant="outline" data-prompt-use-file @click="usePromptFile">Use a prompt file…</Button>
                </div>
                <span data-prompt-trade class="text-xs text-muted-foreground">Either replaces the run: a box runs a command or asks a model, never both.</span>
              </div>
            </template>

            <template v-else>
              <label data-form-field="workflow" class="flex flex-col gap-1">
                <span :class="label">workflow (the bundle it runs)</span>
                <select data-input="workflow" :value="text(spec.workflow)" :class="control" @change="set('workflow', valueOf($event) || undefined)">
                  <option value="">pick a bundle</option>
                  <option v-for="b in options(bundles, spec.workflow)" :key="b" :value="b">{{ b }}</option>
                </select>
              </label>
              <label data-form-field="each" class="flex flex-col gap-1">
                <span :class="label">each (run once per item of a list input)</span>
                <select data-input="each" :value="text(spec.each)" :disabled="!listInputs.length && !text(spec.each)" :class="control" @change="set('each', valueOf($event) || undefined)">
                  <option value="">once</option>
                  <option v-for="i in options(listInputs, spec.each)" :key="i" :value="i">{{ i }}</option>
                </select>
                <span v-if="!listInputs.length" class="text-xs text-muted-foreground">None of the box's inputs is a list.</span>
              </label>
              <button
                v-if="text(spec.workflow) && bundles.includes(text(spec.workflow))"
                type="button"
                data-bundle-open
                class="self-start rounded-md border border-border px-2.5 py-1 text-[13px] font-medium hover:bg-muted"
                @click="emit('openBundle', text(spec.workflow))"
              >
                Open {{ text(spec.workflow) }}
              </button>
              <div data-bundle-ports class="flex flex-col gap-1 rounded-md border border-border p-2 font-mono text-xs">
                <template v-if="ports">
                  <span>reads {{ ports.inputs.join(", ") || "nothing" }}</span>
                  <span>hands back {{ ports.outputs.join(", ") || "nothing" }}</span>
                </template>
                <span v-else data-bundle-ports-unknown class="font-sans text-muted-foreground">{{
                  text(spec.workflow) ? `What ${text(spec.workflow)} reads and hands back is still loading, or the workflow could not be read.` : "Pick a bundle to see what it reads and hands back."
                }}</span>
              </div>
            </template>
          </section>

          <!-- the side column: everything else the type reads -->
          <section class="flex min-h-0 flex-col gap-3 sm:overflow-y-auto sm:pr-1">
            <label v-if="false" data-form-field="protocol" class="flex flex-col gap-1">
              <span :class="label">protocol</span>
              <select data-input="protocol" :value="text(spec.protocol) || 'WORK'" :class="control" @change="set('protocol', valueOf($event))">
                <option v-for="p in NODE_KINDS" :key="p" :value="p">{{ p }}</option>
              </select>
            </label>
            <label v-if="type === 'WORK' || type === 'SUPERVISOR_WORKERS' || type === 'K_INDEPENDENT_TEAMS'" data-form-field="role" class="flex flex-col gap-1">
              <span :class="label">role</span>
              <select data-input="role" :value="role" :class="control" @change="set('role', valueOf($event))">
                <option value="">pick a role</option>
                <option v-for="r in options(catalog.roles, role)" :key="r" :value="r">{{ r }}</option>
              </select>
            </label>
            <div v-if="type === 'SUPERVISOR_WORKERS'" data-form-field="role" class="grid grid-cols-2 gap-2">
              <label v-for="s in ['supervisor', 'worker'] as const" :key="s" class="flex flex-col gap-1">
                <span :class="label">{{ s }} role</span>
                <select :data-input="`role.${s}`" :value="text(teamRole[s])" :class="control" @change="setTeamRole(s, valueOf($event))">
                  <option value="">pick a role</option>
                  <option v-for="r in options(catalog.roles, teamRole[s])" :key="r" :value="r">{{ r }}</option>
                </select>
              </label>
            </div>
            <fieldset v-if="isMeeting" data-meeting-fixed data-form-field="role" class="flex flex-col gap-1 rounded-md border border-border p-2">
              <legend :class="[label, 'mb-1']">seats (the protocol's are fixed)</legend>
              <div class="flex flex-wrap gap-x-3 gap-y-1 font-mono text-xs">
                <label v-for="r in roleChoices" :key="r" class="inline-flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    :data-meeting-role="r"
                    :data-fixed="fixedRole(r) ? 'true' : undefined"
                    :checked="meetingRoles.includes(r)"
                    :disabled="fixedRole(r) && meetingRoles.includes(r)"
                    @change="toggleRole(r, ($event.target as HTMLInputElement).checked)"
                  />{{ r }}<span v-if="fixedRole(r)" class="font-sans text-muted-foreground">(protocol)</span>
                </label>
              </div>
              <span v-if="!meeting" class="text-xs text-muted-foreground">The catalog did not say the protocol's seats and inputs.</span>
              <span v-else class="text-xs text-muted-foreground">The protocol reads {{ meeting.inputs.join(", ") }}; the box may read more (its inputs below).</span>
              <Button v-if="unseated.length" type="button" size="xs" variant="outline" data-meeting-seat class="self-start" @click="seat">Add the protocol's {{ unseated.join(", ") }}</Button>
            </fieldset>

            <label v-if="showSession" data-form-field="session" class="flex flex-col gap-1">
              <span :class="label">session (continue a conversation)</span>
              <select data-input="session" :value="text(spec.session)" :disabled="!sessionChoices.length && !text(spec.session)" :class="control" @change="set('session', valueOf($event) || undefined)">
                <option value="">a new one</option>
                <option v-for="s in options(sessionChoices, spec.session)" :key="s" :value="s">{{ s }}</option>
              </select>
              <span v-if="sessionReason" data-session-reason class="text-xs text-muted-foreground">{{ sessionReason }}</span>
            </label>
            <label v-if="isMeeting" data-form-field="advisor" class="flex flex-col gap-1">
              <span :class="label">advisor</span>
              <input data-input="advisor" :value="text(spec.advisor)" :class="[control, 'font-mono']" @change="setText('advisor', $event)" />
            </label>

            <div data-form-field="inputs" class="flex flex-col gap-1">
              <span :class="label">inputs</span>
              <InputsEditor
                ref="inputsEditor"
                :key="node.id"
                :inputs="inputs"
                :readable="readableRows"
                :workflow-inputs="graph.inputs"
                :is-run-box="isRunBox"
                :fixed="protocolInputs"
                @update="(next) => set('inputs', next)"
              />
            </div>
            <div v-if="missing.length" data-form-field="missing" class="flex flex-col gap-1 rounded-md border border-warn p-2">
              <span class="text-xs text-muted-foreground">{{ check?.name }} reads these, which the box does not list:</span>
              <div class="flex flex-wrap gap-1">
                <button v-for="m in missing" :key="m" type="button" :data-input-missing="m" class="rounded-full bg-warn px-2 py-px font-mono text-xs text-warn-foreground hover:ring-1 hover:ring-ring" @click="addInput(m)">+ {{ m }}</button>
              </div>
            </div>

            <div v-if="isRunBox && argNames.length" data-form-field="args" class="flex flex-col gap-1.5">
              <span :class="label">args</span>
              <label v-for="a in argNames" :key="a" class="flex flex-col gap-0.5">
                <span class="font-mono text-xs">
                  {{ a }}{{ check?.args.includes(a) ? " (required)" : "" }}
                  <span v-if="check && !check.args.includes(a)" :data-arg-undeclared="a" class="font-sans text-muted-foreground">not declared by {{ check.name }}</span>
                </span>
                <input :data-arg="a" :value="argText(args[a])" :class="[control, 'font-mono']" placeholder="a value, or [a, b] for a list" @change="setArg(a, $event)" />
              </label>
            </div>

            <div data-form-field="outputs" class="flex flex-col gap-1">
              <span :class="label">outputs</span>
              <p v-if="refusal" data-rename-refused="output" role="alert" class="text-xs text-danger-foreground">{{ refusal }}</p>
              <OutputsEditor ref="outputsEditor" :key="node.id" :outputs="outputs" :kinds="catalog.kinds" :formats="catalog.formats" @update="setOutputs" @rename="renameOut" />
            </div>

            <label v-if="isPromptBox || isMeeting || isSupervisor || isKin" data-form-field="steps" class="flex flex-col gap-1">
              <span :class="label">steps (a count or a config path)</span>
              <input data-input="steps" :value="text(spec.steps)" :class="[control, 'font-mono']" @change="setSteps" />
            </label>
            <label v-if="isPromptBox" data-form-field="tools" class="flex flex-col gap-1">
              <span :class="label">tools (comma separated)</span>
              <input data-input="tools" :value="(Array.isArray(spec.tools) ? spec.tools : []).join(', ')" :class="[control, 'font-mono']" @change="setTools" />
            </label>
            <label v-if="type === 'SUPERVISOR_WORKERS'" data-form-field="workers" class="flex flex-col gap-1">
              <span :class="label">workers (at most this many at once)</span>
              <input data-input="workers" type="number" min="1" :value="text(spec.workers)" :class="control" @change="setWorkers" />
            </label>
            <label v-if="type !== 'WORK'" data-form-field="on_fail" class="flex flex-col gap-1">
              <span :class="label">on_fail</span>
              <select data-input="on_fail" :value="text(spec.on_fail) || 'block'" :class="control" @change="set('on_fail', valueOf($event) === 'block' ? undefined : valueOf($event))">
                <option value="block">block (the card stops)</option>
                <option value="continue">continue</option>
              </select>
            </label>
            <fieldset v-if="type !== 'WORK'" data-form-field="events" class="grid grid-cols-2 gap-2">
              <legend :class="[label, 'mb-1']">events (the kinds its outcomes emit)</legend>
              <label v-for="o in ['done', 'failed'] as const" :key="o" class="flex flex-col gap-0.5">
                <span class="text-xs">{{ o }}</span>
                <input :data-input="`events.${o}`" :value="text(events[o])" :class="[control, 'font-mono']" @change="setEvent(o, $event)" />
              </label>
            </fieldset>
          </section>
        </div>

        <div class="flex items-center gap-2 border-t border-border pt-3">
          <Button type="button" size="sm" variant="destructive" data-remove-node @click="emit('remove', node.id)">Remove box</Button>
          <span class="grow" />
          <Button type="button" size="sm" data-node-done @click="close">Done</Button>
        </div>
      </form>

      <PromptFileDialog v-model:open="dialog" :roles="catalog.roles" :fields="promptFields" :hub="catalog.prompt_files" :role="role || undefined" @create="created" />
    </DialogContent>
  </Dialog>
</template>
