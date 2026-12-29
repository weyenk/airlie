---
name: qa-performance
description: "Airlie QA guidelines for performance tests (Performance and load — Core Web Vitals, budgets, latency percentiles, load/soak tests). Use when planning, writing or reviewing tests at this layer."
summary: Performance and load — Core Web Vitals, budgets, latency percentiles, load/soak tests
version: 1.0.1
---
# Performance Testing Guidelines

*Portable QA reference. Authored 2026-12-28.*

**Context:** Performance testing verifies that a product is fast enough, stable enough and predictable enough
under real load — for the user waiting on a page and for the operator watching a latency graph. It is a quality
attribute like correctness or accessibility, and like those it needs deliberate verification rather than the
assumption that "it feels fast".

**Related pages:** Front-end rendering and component cost sit with the [Component Testing Guidelines](component.md);
full-journey performance smoke sits with the [E2E Testing Guidelines](e2e.md). This page is the standard both
point at.

## Table of Contents

- [Keyed rules](#keyed-rules)
- [1. What Is a Performance Test?](#1-what-is-a-performance-test)
- [2. The Intellectual Foundation](#2-the-intellectual-foundation)
- [3. The Metrics That Matter](#3-the-metrics-that-matter)
- [4. Types of Performance Testing](#4-types-of-performance-testing)
- [5. What to Test](#5-what-to-test)
- [6. Tooling](#6-tooling)
- [7. Where Performance Tests Live](#7-where-performance-tests-live)
- [8. Budgets and CI Gates](#8-budgets-and-ci-gates)
- [9. Coverage Expectations](#9-coverage-expectations)
- [10. Performance Test Smells](#10-performance-test-smells)
- [11. Quick Reference Checklist](#11-quick-reference-checklist)
- [Changelog](#changelog)
- [Further Reading](#further-reading)

## Keyed rules

Cite these when planning, writing or reviewing performance tests. Keys are stable: never reused, never
renumbered. The section named in each row elaborates the rule.

| Key | Rule | Elaborated in |
| --- | --- | --- |
| `performance-01` | Judge against the Core Web Vitals thresholds — LCP ≤ 2.5 s, INP ≤ 200 ms, CLS ≤ 0.1 — on real-user data; lab metrics diagnose, field data decides. | [§3](#3-the-metrics-that-matter) |
| `performance-02` | Every critical page and endpoint has a performance budget (metric thresholds, weight, request count) enforced in CI; a regression past budget blocks the change. | [§8](#8-budgets-and-ci-gates) |
| `performance-03` | Backend performance is measured in latency percentiles (p50/p95/p99), throughput and error rate under realistic load — never averages alone. | [§3](#3-the-metrics-that-matter), [§5](#5-what-to-test) |
| `performance-04` | Load tests run against a production-equivalent environment with realistic data volumes; never against production, never against an empty database. | [§4](#4-types-of-performance-testing) |
| `performance-05` | A performance regression is a bug: reproduce it, attribute it, fix it or quarantine it with a ticket; thresholds are never silently loosened. | [§10](#10-performance-test-smells) |
| `performance-06` | Optimize the measured bottleneck, not the guess: profile before and after; a change with no measurement is not a performance fix. | [§5](#5-what-to-test) |
| `performance-07` | Synthetic lab tests (Lighthouse, TBT) gate the build; field data (`web-vitals` RUM) gates the release. | [§6](#6-tooling), [§8](#8-budgets-and-ci-gates) |
| `performance-08` | Performance tests are deterministic enough to gate: fixed environment, stated cache state, repeated runs, median reported. | [§4](#4-types-of-performance-testing) |
| `performance-09` | The critical rendering path is measured (TTFB, FCP, LCP); render-blocking resources, image weight and third-party scripts are budgeted. | [§5](#5-what-to-test) |
| `performance-10` | Timeouts, retries, connection pools and caches are configured and tested under load; a slow dependency degrades gracefully, not catastrophically. | [§5](#5-what-to-test) |
| `performance-11` | Third-party and external dependencies are stubbed or sandboxed in load tests; no live third party is called at load. | [§4](#4-types-of-performance-testing) |
| `performance-12` | Critical services are soak-tested — sustained load over time — for leaks and degradation, not only short bursts. | [§4](#4-types-of-performance-testing) |

## 1. What Is a Performance Test?

A performance test measures how a system behaves under demand: how long a page takes to become useful, how long
an endpoint takes at the 95th percentile under ten times normal traffic, whether a service leaks memory over an
eight-hour soak, whether a change made things slower. It answers questions functional tests cannot: *correct*
and *fast* are different properties, and a suite that only proves correctness can ship a product that is too
slow to use.

Performance testing splits into two halves that need different tooling and different gates:

- **Front-end / user-perceived performance** — what the user waits for: loading (LCP), interactivity (INP),
  visual stability (CLS), and the diagnostics behind them (TTFB, FCP, TBT).
- **Back-end / system performance** — what the system sustains: latency percentiles, throughput, error rate,
  resource utilisation, and behaviour under load, stress, soak and spike.

## 2. The Intellectual Foundation

- **Ilya Grigorik** — *High Performance Browser Networking* (O'Reilly, 2013) is the reference on the network
  and transport layer beneath web performance: latency and bandwidth, TCP/TLS handshakes, HTTP/1.1 vs HTTP/2,
  connection reuse, caching. Grigorik past-co-chaired the W3C Web Performance Working Group. His core lesson:
  performance is won or lost in round trips and protocol choices, not in micro-optimisations.
- **Steve Souders** — *Even Faster Web Sites* (2009) codified the practice of measuring first: the waterfall,
  the importance of the front-end, and the discipline of a performance budget. Souders' framing — "speed is a
  feature" — is why budgets are enforced in CI rather than admired in a dashboard.
- **Google web.dev / Core Web Vitals** — the current field-metric standard: **LCP** (loading), **INP**
  (interactivity), **CLS** (visual stability), with recommended thresholds and the `web-vitals` JavaScript
  library for real-user measurement. INP became a stable Core Web Vital in 2024, replacing FID; TBT is the lab
  proxy for INP because a laboratory run has no user input.
- **Martin Thompson / mechanical sympathy** (backend lineage) — the systems view: know your hardware, measure
  tail latency, and respect the queue. Tail latency (p99), not the mean, is what users feel when the system is
  under pressure.

## 3. The Metrics That Matter

### Field metrics (Core Web Vitals) — what decides

| Metric | Measures | Good threshold |
| --- | --- | --- |
| **LCP** (Largest Contentful Paint) | Loading — when the main content is visible | ≤ 2.5 s from start of load |
| **INP** (Interaction to Next Paint) | Interactivity — responsiveness to input | ≤ 200 ms |
| **CLS** (Cumulative Layout Shift) | Visual stability — unexpected movement | ≤ 0.1 |

These are measured from real users (`web-vitals`: `onLCP`, `onINP`, `onCLS`). They are the release gate
(`performance-01`, `performance-07`).

### Lab / diagnostic metrics — what explains

- **TTFB** (Time to First Byte) and **FCP** (First Contentful Paint) diagnose loading: a slow TTFB points at
  server response, a slow FCP with a fast TTFB points at render-blocking resources.
- **TBT** (Total Blocking Time) is the laboratory proxy for INP; Lighthouse cannot measure INP because a lab run
  has no user input, so TBT stands in during the build.

### Backend metrics

- **Latency percentiles** — p50, p95, p99. The mean hides the tail; the tail is the user experience under load
  (`performance-03`).
- **Throughput** — requests/sec sustained; **error rate** — failures under load; **utilisation** — CPU, memory,
  connection pools, queue depth.
- **Saturation point** — the load at which latency begins to climb nonlinearly; capacity planning lives here.

## 4. Types of Performance Testing

| Type | Question | When |
| --- | --- | --- |
| **Load** | Does the system meet its targets at expected peak traffic? | Every release for critical paths; nightly for the rest. |
| **Stress** | Where does it break, and how does it fail? | Before launch of a new critical service; after major changes. |
| **Soak / endurance** | Does it degrade over hours (leaks, connection buildup)? | Nightly/weekly for critical services (`performance-12`). |
| **Spike** | Can it absorb sudden surges without collapsing? | Before events, launches, seasonal peaks. |
| **Benchmark / micro** | Is this function/component faster than before? | On every change to a hot path (`performance-06`). |
| **Capacity** | How much traffic before we need more hardware? | Planning cycles. |

Environment rules (`performance-04`, `performance-08`, `performance-11`):

- Run against a **production-equivalent** environment with **realistic data volumes** — an empty database or a
  tiny dataset produces flattering, meaningless numbers.
- **Never load-test production.** Sandboxed dependencies and stubbed third parties only.
- State the conditions: warmed or cold caches, instance sizes, network conditions. Repeat runs and report the
  **median**; a single run is an anecdote.

## 5. What to Test

### Front-end

- The **critical rendering path** of every key page: TTFB, FCP, LCP, and what blocks them
  (`performance-09`).
- **Asset weight and count**: images (format, dimensions, lazy-loading), scripts (bundle size, code splitting),
  fonts (preloading, `font-display`), third-party scripts (budgeted, deferred, or removed).
- **Interaction cost**: long tasks that push INP past 200 ms; event handlers that block the main thread.
- **Layout stability**: images and embeds with reserved space; no insertion that shifts content (CLS).

### Back-end

- **Endpoint latency at p95/p99** under expected and peak load, with realistic payloads.
- **Dependency behaviour**: timeouts, retries with backoff, circuit breakers, connection-pool sizing; a slow
  downstream must degrade gracefully, not cascade (`performance-10`).
- **Caching**: hit ratio, invalidation, stampede protection.
- **Resource limits**: memory leaks over a soak, file-descriptor and connection growth, queue buildup.

### The discipline of measurement (`performance-06`)

Profile before changing, change one thing, measure after. A "performance improvement" with no before/after
number is a guess. Keep the numbers: they are the regression record.

## 6. Tooling

| Layer | Tool | Use |
| --- | --- | --- |
| Field metrics | **`web-vitals`** + RUM backend | Real-user LCP/INP/CLS; the release gate. |
| Lab / front-end | **Lighthouse**, **PageSpeed Insights**, **WebPageTest** | Critical-path diagnostics, TBT, budgets in CI. |
| Load / backend | **k6**, **Gatling**, **Locust**, **JMeter**, **Artillery** | Scripted load, stress, soak against an environment. |
| Micro-benchmark | **Vitest bench**, **pytest-benchmark**, **Caliper** | Hot-path before/after comparisons. |
| Profiling | **Chrome DevTools**, **clinic.js**, language profilers | Finding the actual bottleneck. |

## 7. Where Performance Tests Live

- **Budget checks (front-end)** live with the build: a Lighthouse/budget assertion on key pages, run per PR
  (`performance-02`, `performance-07`).
- **Load/soak suites** live in a dedicated performance pipeline, not the unit or functional CI step: they are
  slow, environmental and need their own runner and reporting.
- **Micro-benchmarks** live beside the hot path they measure, runnable on demand.
- **Field-metric dashboards** are the release gate, reviewed per deploy, not per commit.

Keep performance tests out of the unit/functional suites: mixing a 20-minute soak into a 2-minute gate trains
people to ignore slow feedback.

## 8. Budgets and CI Gates

A **performance budget** is a written limit: metric thresholds, maximum asset weight, maximum request count,
maximum bundle size. It is only real if CI enforces it.

- Set budgets per critical page/endpoint from the field thresholds and the product's targets.
- Fail the build when a change pushes a budget past its limit (`performance-02`).
- Review budget changes like code changes: loosening a threshold is a decision, with a reason, not a tweak
  (`performance-05`).
- Gate the **build** on lab metrics (Lighthouse/TBT) and the **release** on field metrics (RUM LCP/INP/CLS).

## 9. Coverage Expectations

| Context | Guideline |
| --- | --- |
| New critical page or endpoint | Budget defined and enforced; load test at expected peak; p95/p99 recorded. |
| Change to a hot path | Before/after benchmark attached to the change. |
| New dependency or integration | Timeout/retry/circuit-breaker behaviour tested under a slow/failing dependency. |
| Critical long-running service | Soak test scheduled; leak/degradation trend watched. |
| Existing page being modified | Budget not regressed; add coverage for the changed state. |

## 10. Performance Test Smells

| Smell | Why it is a problem | Fix |
| --- | --- | --- |
| **Testing against production** | Risky, unreliable, polls real data. | Production-equivalent environment with realistic data. |
| **Empty-database benchmarks** | Flattering numbers that mean nothing at scale. | Seed realistic volumes; state them. |
| **Averages instead of percentiles** | Hides the tail users actually feel. | Report p50/p95/p99. |
| **Single-run results** | Noise mistaken for signal. | Repeat; report median; state conditions. |
| **Optimizing without profiling** | Guesses; may regress other paths. | Measure before and after; one change at a time. |
| **Silently loosening budgets** | The budget stops meaning anything. | Threshold changes are reviewed decisions with a reason. |
| **Load tests calling live third parties** | Rate limits, cost, flakiness, ethical issues. | Stub or sandbox external dependencies. |
| **Performance tested only manually** | No regression signal; nobody re-runs it. | Encode budgets in CI; automate the load suite. |

## 11. Quick Reference Checklist

* [ ] Core Web Vitals thresholds stated (LCP ≤ 2.5 s, INP ≤ 200 ms, CLS ≤ 0.1) and measured from real users
* [ ] A performance budget exists for the critical page/endpoint and CI enforces it
* [ ] Backend measured in p50/p95/p99, throughput and error rate — not averages
* [ ] Load run against a production-equivalent environment with realistic data volumes
* [ ] Third-party dependencies stubbed or sandboxed; production never loaded
* [ ] Conditions stated (cache state, instance size), runs repeated, median reported
* [ ] Bottleneck profiled before and after; the change carries a measurement
* [ ] Timeouts, retries, circuit breakers and pools configured and tested under a slow dependency
* [ ] Soak/leak coverage scheduled for critical long-running services
* [ ] Build gated on lab metrics; release gated on field metrics
* [ ] Budget/threshold changes reviewed as decisions, with a reason
* [ ] No performance regression merged without a ticket

## Changelog

- **1.0.1 (2026-12-28)** — added the spec `name`/`description` frontmatter (agentskills.io best practices); guideline text unchanged.
- **1.0.0 (2026-12-28)** — initial portable guideline: Core Web Vitals and percentile foundations, twelve
  keyed rules, budget/CI-gate model, tooling and coverage tables.

## Further Reading

- Ilya Grigorik, *High Performance Browser Networking* (O'Reilly, 2013) — [hpbn.co](https://hpbn.co/)
- Steve Souders, *Even Faster Web Sites* (2009)
- [Core Web Vitals](https://web.dev/articles/vitals) — web.dev; [web-vitals](https://github.com/GoogleChrome/web-vitals) measurement library
- [Lighthouse](https://developer.chrome.com/docs/lighthouse/) — lab auditing and budgets
- [k6](https://k6.io/docs/) · [Gatling](https://gatling.io/docs/) · [Locust](https://docs.locust.io/) — load-testing tooling
- [Component Testing Guidelines](component.md) — component-level rendering cost
- [E2E Testing Guidelines](e2e.md) — journey-level performance smoke