---
name: create-performance-tests
description: "Writes the performance tests a story's QA kickoff notes call for, following the performance guideline (budgets, Core Web Vitals, latency percentiles, load against a production-equivalent environment). Point it at the kickoff notes. Test code only."
summary: Writes the performance tests a story's QA kickoff notes call for, following the performance guideline.
---
# Create Performance Tests

Writes the **performance** tests a story's QA kickoff notes call for, following the performance guideline.
Point it at the kickoff notes; it finds the performance section, writes the planned coverage, and reports.

## When to use

Invoke after `create-qa-kickoff-notes` has produced a plan, or when a story changes a critical page, endpoint
or hot path. This skill writes tests only — it does not change product code.

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the
  performance section: the page/endpoint, the budget, the load target, existing coverage, gaps.
- **The guideline** — load the `qa-performance` skill; if it is not available, read `docs/wiki/qa/performance.md`.
  Follow it and cite its keyed rules (`performance-01`…`performance-12`).
- **The code and existing tests** — read the page/endpoint/hot path and any existing budget or load setup.

## Process

1. Read the kickoff notes' performance section.
2. Load and follow the performance guideline.
3. Read the code under test; establish the budget (metric thresholds, weight, request count) for the critical
   page or endpoint.
4. Write the planned tests:
   - **Front-end:** a budget assertion on the critical rendering path (TTFB, FCP, LCP); Core Web Vitals where
     real-user data is available (LCP ≤ 2.5 s, INP ≤ 200 ms, CLS ≤ 0.1).
   - **Back-end:** latency percentiles (p50/p95/p99), throughput and error rate under realistic load, against a
     production-equivalent environment with realistic data volumes.
   - **Hot path:** a before/after micro-benchmark.
5. Profile before and after any optimisation; a change with no measurement is not a fix. Stub or sandbox third
   parties in load tests; never load production.
6. Discover the repo's test command and run the new tests. Report the measured numbers.
7. Report: files written, budget vs measured, rules applied (keyed), environment and data volumes stated,
   deviations, results.

## Rules

- Write test code only. Never modify product code without explicit approval.
- Never loosen a budget or threshold to get green — that is a reviewed decision with a reason.
- Never load production or call live third parties at load.
- Cite the keyed rules you applied; a test that violates one is a finding, not a pass.

## Performance guidance

- Judge against Core Web Vitals on real-user data; lab metrics (Lighthouse, TBT) diagnose, field data decides.
- Backend performance is measured in percentiles, never averages — the tail is the user experience under load.
- State the conditions (cache state, instance size), repeat runs, report the median; a single run is an anecdote.
- Timeouts, retries, circuit breakers and connection pools are configured and tested under a slow dependency.
- Critical long-running services are soak-tested for leaks and degradation, not only short bursts.