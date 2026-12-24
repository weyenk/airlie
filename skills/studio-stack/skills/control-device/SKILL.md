---
name: control-device
description: "Drive iOS Simulator, Android emulator, and other agent-device targets to verify native and mobile apps like a user. Use for simulator/emulator QA, install/open/snapshot/interact/screenshot flows, and live proof on device surfaces. Web pages use browse-web instead."
---

# Control devices and simulators

Drive a running app the way a user would on an iOS Simulator, Android emulator, or other [agent-device](https://agent-device.dev/) target. Read project-local verification instructions for build, install, fixtures, and acceptance scenarios when they exist. Explicit user tool choices and host requirements take precedence.

Use this skill for native / mobile / TV / desktop-app surfaces. For ordinary websites and Electron web renderers over CDP, use **browse-web** instead.

## Prerequisites

Require Node.js `>=22.12`. Check `command -v agent-device` and `agent-device --version`. Run `agent-device doctor` when setup is unclear, and `agent-device help workflow` for the canonical inspect → act → settle → verify loop. The CLI is an external prerequisite, not bundled with studio-stack. If unavailable, report the concrete blocker; do not claim verification passed.

Platform tools:

- **iOS:** Xcode / simctl (this Mac usually has them).
- **Android:** Android SDK + `adb` on PATH. If doctor reports `adb` missing, say so; do not invent an Android path.
- Other targets (HarmonyOS, Vega, cloud providers) only when the user asks and doctor shows them available.

## Session and device claims

Sessions follow the caller's git worktree. Do not take over another agent's booted simulator or emulator. Inspect with `agent-device device status`. Reclaim only with `agent-device device release --stale` when the owner is reclaimable. Prefer a dedicated session name when concurrent workers share a checkout.

## Start a session

If no device is booted and the task needs one:

```bash
agent-device boot --platform ios
# or: agent-device boot --platform android --device Pixel_9_Pro_XL
```

When multiple simulators match equally, `open` / `boot` fail with `AMBIGUOUS_MATCH` and list UDIDs. Pick one explicitly with `--udid` (or `--device` / `--serial` on other platforms); do not retry the ambiguous command unchanged.

```bash
agent-device devices --platform ios
agent-device boot --platform ios --udid A455D22A-B844-4439-8B58-01423EEC8F1A
```

Discover the app id when unknown (`devices`, then `apps`). Never invent bundle IDs or package names, and never open an artifact path as the app id.

```bash
agent-device open Contacts --platform ios --udid A455D22A-B844-4439-8B58-01423EEC8F1A --foreground
# or: agent-device open com.example.app --platform android --foreground
```

`open --foreground` starts the session and returns an initial interactive snapshot with `@refs`. Do not probe first with snapshot/screenshot when the app id is already known. Use `--relaunch` only when a fresh process state is required.

Install when the task needs a build on device:

```bash
agent-device install com.example.app ./dist/App.app --platform ios
agent-device open com.example.app --platform ios --relaunch
```

## Drive and observe

Follow `agent-device help workflow`:

1. Prefer refs from the latest `snapshot -i` (or from a `--settle` diff).
2. Mutate with `press` / `click` / `fill` / `scroll` / `back`, usually with `--settle`.
3. Refresh `snapshot -i` only when the settle diff lacks the next target or did not settle.
4. Verify named expectations with settle diffs, `wait text "…"`, `wait <selector>`, `is`, or `get` — a bare screenshot is not verification.

```bash
agent-device snapshot -i
agent-device press @e2 --settle
agent-device fill @e7 "Ada" --settle
agent-device screenshot ./artifacts/device-check/contact-form.png
```

Use real taps, typing, scrolling, and system UI. Do not bypass the behavior under test with internal state setters. Output full `agent-device` commands; no pipes, grep, or jq wrapping that drops refs.

React Native: dismiss Metro/error overlays when they are not under test (`agent-device help react-native`). Prefer testIDs / ids / selectors over fragile visible text when the app provides them.

## Evidence and cleanup

Create an artifact directory outside disposable app data. Record platform, device, app id, scenario, actions, expected result, and observed result. Inspect screenshots before claiming appearance is correct.

```bash
mkdir -p artifacts/device-check
agent-device snapshot -i > artifacts/device-check/result.txt
agent-device screenshot artifacts/device-check/result.png
```

Close the session this run started, including after failure:

```bash
agent-device close
```

Shut down a simulator/emulator only if this run booted it:

```bash
agent-device shutdown --platform ios
# or: agent-device shutdown --platform android --device Pixel_9_Pro_XL
```

Keep evidence files. Report unverified paths and doctor blockers alongside results.

Docs: [quick start](https://agent-device.dev/docs/quick-start), `agent-device help workflow`, `agent-device help commands`.
