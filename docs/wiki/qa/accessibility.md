---
name: qa-accessibility
description: "Airlie QA guidelines for accessibility tests (Accessible UI — WCAG 2.2 / ARIA, keyboard, screen readers, automated axe checks). Use when planning, writing or reviewing tests at this layer."
summary: Accessible UI — WCAG 2.2 / ARIA, keyboard, screen readers, automated axe checks
version: 1.0.1
---
# Accessibility Testing Guidelines

*Portable QA reference. Authored 2026-12-28.*

**Context:** Accessibility (a11y) testing verifies that a product can be operated by people using assistive
technology (screen readers, keyboard-only navigation, switch access, magnification) and by people with
temporary or situational impairments. It is not a separate product from functional testing — it is a quality
attribute of the same interfaces, verified at the component layer first and audited at the page layer second.

**Related pages:** Component-level a11y assertions live with the [Component Testing Guidelines](component.md)
(§9 already requires axe on key screens); full-page audits and screen-reader passes sit with the
[E2E Testing Guidelines](e2e.md). This page is the standard the other two point at.

## Table of Contents

- [Keyed rules](#keyed-rules)
- [1. What Is an Accessibility Test?](#1-what-is-an-accessibility-test)
- [2. The Intellectual Foundation](#2-the-intellectual-foundation)
- [3. The Standard: WCAG 2.2 and WAI-ARIA](#3-the-standard-wcag-22-and-wai-aria)
- [4. The Guiding Principle: Test Like an Assistive-Technology User](#4-the-guiding-principle-test-like-an-assistive-technology-user)
- [5. What to Test](#5-what-to-test)
- [6. Tooling](#6-tooling)
- [7. Where Accessibility Tests Live](#7-where-accessibility-tests-live)
- [8. Coverage Expectations](#8-coverage-expectations)
- [9. Accessibility Test Smells](#9-accessibility-test-smells)
- [10. Quick Reference Checklist](#10-quick-reference-checklist)
- [Changelog](#changelog)
- [Further Reading](#further-reading)

## Keyed rules

Cite these when planning, writing or reviewing accessibility tests. Keys are stable: never reused, never
renumbered. A new rule takes the next free number; a retired rule keeps its key marked *(deprecated)*.
The section named in each row elaborates the rule.

| Key | Rule | Elaborated in |
| --- | --- | --- |
| `accessibility-01` | Verify against WCAG 2.2 Level AA as the minimum bar unless the story names a higher target. | [§3](#3-the-standard-wcag-22-and-wai-aria) |
| `accessibility-02` | Use native semantic HTML before ARIA; when ARIA is used, its role, state and value must be valid and complete (the first rule of ARIA). | [§3](#3-the-standard-wcag-22-and-wai-aria), [§5](#5-what-to-test) |
| `accessibility-03` | Every interactive element is reachable and operable by keyboard alone, in a sensible order, with a visible focus indicator. | [§4](#4-the-guiding-principle-test-like-an-assistive-technology-user), [§5](#5-what-to-test) |
| `accessibility-04` | Text meets WCAG 2.2 contrast (4.5:1 normal, 3:1 large text) and essential non-text content meets 3:1. | [§5](#5-what-to-test) |
| `accessibility-05` | Every form input has an accessible name, and error messages are programmatically associated with their input and announced. | [§5](#5-what-to-test) |
| `accessibility-06` | Status changes and asynchronous updates are announced through `aria-live`/`role="status"`; nothing important updates silently. | [§5](#5-what-to-test) |
| `accessibility-07` | Motion respects `prefers-reduced-motion`; no auto-playing movement that cannot be paused, stopped or hidden. | [§5](#5-what-to-test) |
| `accessibility-08` | Automated axe scans run on every key component and screen; automated results complement, never replace, manual keyboard and screen-reader verification. | [§6](#6-tooling), [§9](#9-accessibility-test-smells) |
| `accessibility-09` | Focus is managed deliberately: moved into dialogs on open, trapped while open, and restored to the trigger on close. | [§5](#5-what-to-test) |
| `accessibility-10` | Meaningful images and media have text alternatives; decorative media is hidden from assistive technology. | [§5](#5-what-to-test) |
| `accessibility-11` | An accessibility regression is a bug: quarantine and fix it like any other defect; never commit a skipped a11y test without a tracking ticket. | [§9](#9-accessibility-test-smells) |
| `accessibility-12` | Query components the way an assistive technology does — `getByRole` / `getByLabelText` — so semantics are asserted implicitly. | [§4](#4-the-guiding-principle-test-like-an-assistive-technology-user) |

## 1. What Is an Accessibility Test?

An accessibility test verifies that a user interface can be perceived, operated and understood by people who
rely on assistive technology or who are affected by situational constraints (bright sun, one-handed use, a
temporary injury). It answers questions no functional assertion reaches: *Is this button announced as a button?
Can this form be completed without a mouse? Does this error message reach a screen-reader user? Is this text
readable against its background?*

Accessibility failures are silent. A component can pass every functional test, render perfectly, and still be
completely unusable by someone using a screen reader or keyboard-only navigation. That silence is why a11y
needs its own deliberate verification rather than being assumed from passing UI tests.

## 2. The Intellectual Foundation

- **W3C WCAG 2.2** — the Web Content Accessibility Guidelines, a W3C Recommendation (12 December 2024), are
  the international standard for web accessibility. They organise requirements into four principles —
  **Perceivable, Operable, Understandable, Robust** (POUR) — at three conformance levels (A, AA, AAA). WCAG 2.2
  is the baseline every guideline below refers to.
- **W3C WAI-ARIA 1.2** — the Accessible Rich Internet Applications specification (W3C Recommendation, 6 June
  2023) defines roles, states and properties that convey semantics and state to assistive technology for
  dynamic web content that native HTML cannot express.
- **Laura Kalbag** — *Accessibility for Everyone* (2017) argues that accessibility is not a compliance task to
  bolt on but a design practice: the reason for the standard is a person, not an audit. Her framing — start
  from real users' constraints — is the mindset this layer assumes.
- **Heydon Pickering** — *Inclusive Design Patterns* (2016) supplies the pattern library: how to build
  interfaces that are inclusive by construction (correct semantics, focus order, resilient components) rather
  than retrofitting accessibility after the fact.
- **Sarah Horton & Whitney Quesenbery** — *A Web for Everyone* (Rosenfeld Media) is the interaction-design
  reference for designing accessible experiences, from the user's side of the boundary.
- **Deque Systems / axe-core** — the open-source accessibility engine behind most automated a11y tooling
  (axe-core, jest-axe, axe DevTools, Pa11y). It encodes a large subset of WCAG as machine-checkable rules and
  is the standard automated complement to manual testing.

## 3. The Standard: WCAG 2.2 and WAI-ARIA

WCAG 2.2 success criteria are numbered (`2.1.1 Keyboard`, `1.4.3 Contrast (Minimum)`, `4.1.2 Name, Role,
Value`, …) and scoped to conformance levels. **Level AA is the practical minimum** for most products: it covers
contrast, keyboard operability, text alternatives and the robustness criteria that matter day to day. AAA is
aspired to, not mandated.

| Level | Meaning |
| --- | --- |
| **A** | The minimum floor; failures block some users entirely. |
| **AA** | The widely-adopted target (and the bar most law and procurement reference). |
| **AAA** | The highest bar; often aspirational for specific content types. |

WAI-ARIA's **first rule of ARIA**: do not use ARIA if a native HTML element or attribute already expresses the
semantics. A `<button>` is announced as a button, is focusable, and responds to Enter and Space with no extra
work. `<div onclick>` is none of those unless you add `role="button"`, `tabindex="0"`, and key handlers — and
then you must keep all of them correct. Prefer the native element; reach for ARIA only for patterns HTML lacks
(comboboxes, trees, complex grids, live regions).

## 4. The Guiding Principle: Test Like an Assistive-Technology User

The same principle as component testing — *the more your tests resemble the way your software is used, the more
confidence they give* — taken to its logical end. An assistive technology does not see your CSS, your component
tree or your `data-testid`. It sees the accessibility tree: names, roles, states, and document order.

- **Query by role and accessible name** (`getByRole('button', { name: /place order/i })`,
  `getByLabelText(/email/i)`). If a query cannot find the element the way a screen reader would name it, the
  component is not accessible — the test failure is the finding.
- **Operate by keyboard.** Tab through the interface; activate with Enter/Space; dismiss with Escape. If a
  flow cannot be completed without a mouse, it fails `accessibility-03`.
- **Assert what is announced, not what is rendered.** A visually present error that is not associated with its
  input is invisible to a screen-reader user.

## 5. What to Test

### Semantics and structure (`accessibility-02`, `accessibility-12`)

- Headings form a logical outline; there is exactly one `h1` per view; heading levels do not skip.
- Landmarks (`main`, `nav`, `header`, `footer`) exist where the layout promises them.
- Interactive elements have a correct role and an accessible name; `aria-*` states reflect reality
  (`aria-expanded`, `aria-pressed`, `aria-selected`, `aria-disabled`).
- Decorative images are `alt=""` or `aria-hidden`; meaningful images have descriptive alternative text.

### Keyboard operability (`accessibility-03`, `accessibility-09`)

- Every interactive element is focusable in a sensible order; focus is never trapped except in a modal, and
  then it is trapped correctly and restored on close.
- A visible focus indicator exists on every focusable element (never `outline: none` without a replacement).
- Custom widgets implement the expected keys (Arrow keys in a listbox/tabs, Escape to dismiss, Enter to submit).

### Perceivability (`accessibility-04`, `accessibility-07`, `accessibility-10`)

- Colour contrast: 4.5:1 for normal text, 3:1 for large text (≥ 18pt / ≥ 14pt bold), 3:1 for essential
  graphical objects and UI component boundaries (WCAG 2.2 non-text contrast).
- Information is never conveyed by colour alone (status dots, links in prose, chart series).
- Motion: honour `prefers-reduced-motion`; anything that moves, blinks or auto-advances can be paused,
  stopped or hidden (WCAG 2.2 *Pause, Stop, Hide* and *Reduced Motion*).

### Forms and feedback (`accessibility-05`, `accessibility-06`)

- Every input has an associated `<label>` or `aria-label`; required fields are marked programmatically.
- Validation errors are linked to their input (`aria-describedby`) and announced; the error summary, if any,
  receives focus on submit.
- Asynchronous status (saving, loading, success, failure) is announced via `role="status"` / `aria-live="polite"`
  (or `assertive` for interruptions); nothing important changes silently.

## 6. Tooling

| Layer | Tool | Use |
| --- | --- | --- |
| Component | **jest-axe** / **axe-core** | `expect(await axe(container)).toHaveNoViolations()` on every key component and screen. |
| Component | **Testing Library** role/label queries | Assert semantics implicitly (`getByRole`, `getByLabelText`). |
| Page / build | **Pa11y** / **Lighthouse** / **axe DevTools** | Full-page audits in CI and during development. |
| Manual | **VoiceOver** (macOS/iOS), **NVDA** (Windows), **TalkBack** (Android) | Keyboard-only and screen-reader passes on critical flows. |
| Manual | **Keyboard-only** | Tab/Enter/Space/Escape through every flow; no mouse. |

Automated tools catch a large subset of WCAG (roughly a third to half of criteria, per Deque's own mapping)
but cannot judge meaning, focus order quality, or announcement clarity. **Automation is a floor, not a ceiling**
(`accessibility-08`).

## 7. Where Accessibility Tests Live

- **Component layer (primary).** A11y assertions belong with the component that owns the behaviour: axe scans,
  role/label queries, keyboard interaction, focus management. This is the cheapest place to catch regressions.
- **Page / acceptance layer.** Full-page audits (Pa11y/Lighthouse/axe) and keyboard-only passes over critical
  flows, embedded in acceptance tests.
- **E2E layer (smoke).** A minimal set — the most critical journey completed keyboard-only plus one screen-reader
  smoke — run as a deployment gate, not on every PR.

Do not push a11y verification only to E2E: by then the failure is expensive to diagnose and the layer is slow.

## 8. Coverage Expectations

| Context | Guideline |
| --- | --- |
| New screen or feature | axe scan clean; keyboard-only completion of the primary flow; error and loading states announced. |
| New interactive component | axe clean; role + accessible name asserted; keyboard operability tested; focus behaviour verified. |
| Form | Every input has an accessible name; validation errors associated and announced; required state conveyed. |
| Design-system component | A11y is part of "done" — no component ships without an axe-clean scan and a keyboard pass. |
| Existing screen being modified | Do not regress; add a11y coverage for the changed state (Boy Scout rule). |

## 9. Accessibility Test Smells

| Smell | Why it is a problem | Fix |
| --- | --- | --- |
| **Trusting axe alone** | Automated scans miss meaning, focus order and announcement quality. | Pair every scan with a manual keyboard/screen-reader pass on critical flows. |
| **`div` + `onClick` as a button** | Not focusable, not announced, no key handling. | Use a native `<button>`; add ARIA only when HTML cannot express the pattern. |
| **`outline: none` with no replacement** | Keyboard users lose their place. | Provide a visible focus style; never remove focus indication without replacing it. |
| **Colour-only status** | Invisible to colour-blind and screen-reader users. | Add text, icon or pattern; never encode meaning in colour alone. |
| **Skipping a11y tests** | Silent rot; the suite lies about what it covers. | Fix or quarantine with a tracking ticket (`accessibility-11`). |
| **A11y tested only at E2E** | Slow, expensive to diagnose, blocks releases. | Move assertions down to the component layer; keep only a smoke set at E2E. |
| **Auto-playing motion** | Triggers vestibular disorders; cannot be stopped. | Honour `prefers-reduced-motion`; provide pause/stop controls. |

## 10. Quick Reference Checklist

* [ ] WCAG 2.2 AA is the stated bar for the work under test
* [ ] Native semantic HTML used; ARIA only where HTML falls short, and then complete and valid
* [ ] Every interactive element reachable and operable by keyboard, with visible focus
* [ ] Contrast meets 4.5:1 (text) / 3:1 (large text and essential graphics)
* [ ] Form inputs have accessible names; errors are associated and announced
* [ ] Async status changes are announced (`aria-live` / `role="status"`)
* [ ] Motion honours `prefers-reduced-motion`; nothing auto-plays without a pause control
* [ ] Focus moves into dialogs, is trapped while open, and is restored on close
* [ ] Meaningful media has text alternatives; decorative media is hidden
* [ ] axe scan is clean on key components/screens, complemented by manual verification
* [ ] Queries use `getByRole` / `getByLabelText`, asserting semantics implicitly
* [ ] No committed skipped a11y test without a tracking ticket

## Changelog

- **1.0.1 (2026-12-28)** — added the spec `name`/`description` frontmatter (agentskills.io best practices); guideline text unchanged.
- **1.0.0 (2026-12-28)** — initial portable guideline: WCAG 2.2 / WAI-ARIA foundation, twelve keyed rules,
  component-first placement, tooling and coverage tables.

## Further Reading

- [WCAG 2.2](https://www.w3.org/TR/WCAG22/) — W3C Recommendation, 12 December 2024
- [WAI-ARIA 1.2](https://www.w3.org/TR/wai-aria-1.2/) — W3C Recommendation, 6 June 2023
- [How to Meet WCAG (Quickref)](https://www.w3.org/WAI/WCAG22/quickref/) — the searchable success-criteria reference
- Laura Kalbag, *Accessibility for Everyone* (2017)
- Heydon Pickering, *Inclusive Design Patterns* (2016)
- Sarah Horton & Whitney Quesenbery, *A Web for Everyone* (Rosenfeld Media)
- [axe-core](https://github.com/dequelabs/axe-core) — Deque Systems' accessibility engine
- [The A11Y Project](https://www.a11yproject.com/) — community checklist and patterns
- [Component Testing Guidelines](component.md) — where component-level a11y assertions live
- [E2E Testing Guidelines](e2e.md) — where page-level audits and smoke passes live