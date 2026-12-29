---
name: create-security-tests
description: "Writes the security tests a story's QA kickoff notes call for, following the security guideline (threat-model first, authn/authz and object-level authz, injection against real sinks, no secrets, sandboxed targets). Point it at the kickoff notes. Test code only."
summary: Writes the security tests a story's QA kickoff notes call for, following the security guideline.
---
# Create Security Tests

Writes the **security** tests a story's QA kickoff notes call for, following the security guideline. Security
tests are written from the attacker's side of the boundary. Point it at the kickoff notes; it finds the
security section, threat-models the change, writes the planned tests, and reports.

## When to use

Invoke after `create-qa-kickoff-notes` has produced a plan, or when a story touches auth, input handling,
secrets, dependencies or a trust boundary. This skill writes tests only — it does not change product code.

## Inputs

- **Kickoff notes** — an argument (path or pasted text), else `qa/kickoff-notes/`, else ask. Find the security
  section: the threats identified, the surfaces, existing coverage, gaps.
- **The guideline** — load the `qa-security` skill; if it is not available, read `docs/wiki/qa/security.md`.
  Follow it and cite its keyed rules (`security-01`…`security-12`).
- **The code** — read the entry points, trust boundaries and the code under test.

## Process

1. Read the kickoff notes' security section.
2. **Threat-model first (`security-04`):** enumerate assets, entry points, trust boundaries and threats (STRIDE
   as a prompt). Derive the test cases from the threats. If the kickoff notes have no threat model, build a
   short one before writing tests.
3. Load and follow the security guideline.
4. Write the planned tests:
   - **Authn/authz** at every protected boundary, including the denied path (401/403); **object-level
     authorization** (IDOR/BOLA) — cross-user/cross-tenant access refused.
   - **Injection** classes against the sink they actually reach (SQL, command, XSS, path traversal, SSRF,
     mass assignment); external input treated as untrusted.
   - **Secrets** never logged/printed/committed; error paths do not leak them.
   - **Abuse and limits:** rate limiting, brute-force protection, resource ceilings.
5. Use sandboxed targets and controlled payloads; never attack production or third parties.
6. Discover the repo's test command and run the new tests. Iterate until they pass, or report the failure.
7. Report: files written, threats covered vs the plan, rules applied (keyed), SAST/SCA/secret-scan status,
   deviations, test results.

## Rules

- Write test code only. Never modify product code without explicit approval.
- Never disable a rule, threshold or control to get green — a security regression is a P1.
- Never attack production or third parties; sandboxed targets only.
- A finding that cannot be fixed is escalated with documented risk acceptance, never closed silently.
- Cite the keyed rules you applied; a test that violates one is a finding, not a pass.

## Security guidance

- Place each control test at the layer that owns it: authn/authz and injection at functional, dependency and
  config at build, abuse journeys at E2E.
- Scan dependencies (SCA); a high or critical finding blocks release or carries a documented, approved
  exception.
- Use approved cryptographic primitives and TLS; never invent crypto.
- Reference OWASP ASVS identifiers (e.g. `v5.0.0-1.2.5`) when a finding needs a stable, versioned citation.
- A clean scanner run is a floor, not a verdict — reasoning about *this* system's threats is what finds the rest.