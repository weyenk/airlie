---
name: qa-security
description: "Airlie QA guidelines for security tests (Security testing — authn/authz, injection, threat modeling, OWASP WSTG/ASVS, secrets). Use when planning, writing or reviewing tests at this layer."
summary: Security testing — authn/authz, injection, threat modeling, OWASP WSTG/ASVS, secrets
version: 1.0.1
---
# Security Testing Guidelines

*Portable QA reference. Authored 2026-12-28.*

**Context:** Security testing verifies that a product resists deliberate attack: that an attacker cannot read
another user's data, inject a command, steal a credential, or exhaust a service. It is adversarial by nature —
the test is written from the attacker's side of the boundary — and it needs its own discipline, because a
functional suite proves a feature works for an honest user, never that it fails safely for a dishonest one.

**Related pages:** Authorization and input-validation tests live with the [Functional Testing Guidelines](functional.md);
abuse-case journeys sit with the [E2E Testing Guidelines](e2e.md); dependency and build gates are an ops concern
documented with the deployment guidance. This page is the standard all of them point at.

## Table of Contents

- [Keyed rules](#keyed-rules)
- [1. What Is a Security Test?](#1-what-is-a-security-test)
- [2. The Intellectual Foundation](#2-the-intellectual-foundation)
- [3. The Standards: OWASP WSTG and ASVS](#3-the-standards-owasp-wstg-and-asvs)
- [4. Threat-Model First](#4-threat-model-first)
- [5. What to Test](#5-what-to-test)
- [6. Tooling](#6-tooling)
- [7. Where Security Tests Live](#7-where-security-tests-live)
- [8. Coverage Expectations](#8-coverage-expectations)
- [9. Security Test Smells](#9-security-test-smells)
- [10. Quick Reference Checklist](#10-quick-reference-checklist)
- [Changelog](#changelog)
- [Further Reading](#further-reading)

## Keyed rules

Cite these when planning, writing or reviewing security tests. Keys are stable: never reused, never renumbered.
The section named in each row elaborates the rule.

| Key | Rule | Elaborated in |
| --- | --- | --- |
| `security-01` | Verify authentication and authorization at every protected boundary; test the denied path (401/403), not only the allowed one. | [§5](#5-what-to-test) |
| `security-02` | Test object-level authorization (IDOR/BOLA): a caller must not reach another user's or tenant's data by changing an identifier. | [§5](#5-what-to-test) |
| `security-03` | Treat all external input as untrusted — validate, encode, parameterize — and test each injection class against the sink it actually reaches. | [§5](#5-what-to-test) |
| `security-04` | Threat-model the change before testing it: enumerate assets, entry points and trust boundaries, and derive tests from the threats. | [§4](#4-threat-model-first) |
| `security-05` | Never log, print, commit or expose secrets, tokens or credentials; test that error paths and logs do not leak them. | [§5](#5-what-to-test) |
| `security-06` | Use approved cryptographic primitives and TLS configuration; never invent crypto; verify transport security and certificates. | [§5](#5-what-to-test) |
| `security-07` | Scan dependencies (SCA) for known vulnerabilities; a high or critical finding blocks release or carries a documented, approved exception. | [§6](#6-tooling), [§8](#8-coverage-expectations) |
| `security-08` | A security regression is a P1: fix or quarantine immediately; never silently disable a rule, threshold or control to get green. | [§9](#9-security-test-smells) |
| `security-09` | Place each control test at the layer that owns it: authn/authz and injection at functional, dependency/config at build, abuse journeys at E2E. | [§7](#7-where-security-tests-live) |
| `security-10` | Rate limiting, brute-force protection and resource limits are tested, not assumed. | [§5](#5-what-to-test) |
| `security-11` | Security tests are deterministic and safe: never attack production or third parties; use sandboxed targets and controlled payloads. | [§4](#4-threat-model-first), [§6](#6-tooling) |
| `security-12` | A finding that cannot be fixed is escalated with a documented risk acceptance, never closed silently. | [§9](#9-security-test-smells) |

## 1. What Is a Security Test?

A security test verifies that a system behaves correctly when its inputs are hostile. Where a functional test
asks *"does the feature work?"*, a security test asks *"what happens when someone tries to make it do something
it should not?"* — read another tenant's invoice, inject a shell command through a search box, replay a stolen
session, exhaust the connection pool, or trick the service into leaking a key.

Security failures are asymmetric: the cost of being wrong is far higher than the cost of the test, and the
attacker only needs one gap. That is why security testing is threat-driven (start from what can go wrong),
layered (no single scan or test is sufficient), and adversarial (written from the attacker's perspective).

## 2. The Intellectual Foundation

- **OWASP Web Security Testing Guide (WSTG)** — the OWASP flagship testing resource (v4.2 stable), a
  structured catalogue of web-application test cases across identification, authentication, authorization,
  input validation, error handling and more. It is the practical checklist this guideline distils.
- **OWASP Application Security Verification Standard (ASVS) 5.0.0** — a framework of security *requirements*
  (published 30 May 2025) with stable identifiers of the form `v5.0.0-<chapter>.<section>.<requirement>`
  (e.g. `v5.0.0-1.2.5`, OS command injection). ASVS is the "what must be true" counterpart to WSTG's "how to
  test it".
- **Dafydd Stuttard & Marcus Pinto** — *The Web Application Hacker's Handbook: Finding and Exploiting Security
  Flaws*, 2nd ed. (Wiley, 2011). Stuttard created Burp Suite. The book is the canonical attacker methodology:
  reconnaissance, injection, authentication bypass, access control, and how each flaw is found in practice.
- **Adam Shostack** — *Threat Modeling: Designing for Security* (Wiley, 2014). Shostack drove threat modeling
  at Microsoft's Trustworthy Computing group and helped found the CVE. His work makes threat modeling a
  engineering discipline rather than a whiteboard exercise, and is the basis of §4.
- **Ross Anderson** — *Security Engineering: A Guide to Building Dependable Distributed Systems*, 3rd ed.
  (Wiley, 2020). Anderson, professor of computer security at Cambridge, supplies the academic frame: security
  is an engineering property of a system, governed by economics, incentives and assurance — not a feature added
  at the end.

## 3. The Standards: OWASP WSTG and ASVS

Use the two together. **ASVS** states the requirement ("verify that the application protects against OS command
injection…", `v5.0.0-1.2.5`); **WSTG** states the test cases that verify it. Reference ASVS identifiers when a
finding needs a stable, versioned citation — the `v<version>-` prefix keeps the reference valid across standard
releases.

The OWASP Top Ten is the risk-awareness layer: it tells you which classes (injection, broken access control,
cryptographic failures, SSRF, …) deserve the most attention, but it is not a test plan. WSTG and ASVS are.

## 4. Threat-Model First

Testing security without a threat model is testing in the dark. Before writing security tests, spend a short,
structured pass (Shostack):

1. **Assets** — what is worth protecting (data, money, keys, availability, reputation)?
2. **Entry points** — where does untrusted input arrive (HTTP, queues, files, CLI, third-party webhooks)?
3. **Trust boundaries** — where does data cross from one principal or zone to another (user→service,
   service→database, tenant→tenant)?
4. **Threats** — for each entry point and boundary, what can an attacker do? STRIDE (Spoofing, Tampering,
   Repudiation, Information disclosure, Denial of service, Elevation of privilege) is a usable prompt.
5. **Tests** — each threat that matters becomes a test case; each control that answers a threat is verified.

The output is small — a page, not a programme — and it is what keeps security testing from becoming a random
poke at the codebase. It also feeds `basic-kickoff-check`: a change with no threat model and no security tests
is a finding.

## 5. What to Test

### Authentication and authorization (`security-01`, `security-02`)

- Missing/invalid/expired credentials are rejected (401); insufficient permissions are rejected (403); the
  allowed path works. Test all three, not just the happy path.
- **Object-level authorization (BOLA/IDOR):** request another user's or tenant's resource by changing an id in
  the path, body or header. The service must refuse, not merely hide.
- Session handling: fixation, expiry, logout invalidation, token refresh.
- Privilege escalation: a lower-privileged caller cannot reach an admin action or field.

### Input handling and injection (`security-03`)

- **SQL/command/LDAP injection:** parameterized queries and escaped sinks; test that crafted input is treated as
  data, not code.
- **XSS:** stored and reflected; output encoded for the context (HTML, attribute, JS, URL); CSP in place.
- **Path traversal / LFI:** `../` sequences, encoded variants, null bytes; file access confined to its root.
- **SSRF:** server-side requests to user-controlled URLs; block cloud-metadata and internal ranges.
- **Deserialization, XXE, template injection:** where the stack allows them, test the dangerous parsers.
- **Mass assignment:** a request cannot set fields the caller should not control (`role`, `is_admin`, `price`).

### Secrets, crypto and transport (`security-05`, `security-06`)

- No secret, token, key or credential appears in code, logs, error messages, test fixtures or version control.
- Approved primitives and configurations only (no homegrown crypto); TLS enforced, certificates valid,
  sensitive data encrypted in transit and at rest.

### Abuse and limits (`security-10`)

- Rate limiting and brute-force protection on auth and expensive endpoints.
- Resource limits: payload size, pagination depth, connection counts; a caller cannot exhaust the service.

### Dependencies and configuration (`security-07`)

- Known-vulnerable dependencies (SCA); misconfigured defaults; debug modes; verbose errors that disclose
  internals.

## 6. Tooling

| Layer | Tool class | Examples | Use |
| --- | --- | --- | --- |
| Code | **SAST** | Semgrep, CodeQL, language linters | Static analysis for injection, secrets, dangerous patterns. |
| Running app | **DAST** | OWASP ZAP, Burp Suite, Nuclei | Attack the deployed app in a sandboxed environment. |
| Dependencies | **SCA** | Dependabot, Renovate, Trivy, Grype, `pip-audit`, `npm audit` | Known-CVE scanning of the dependency tree. |
| Secrets | **Secret scanning** | gitleaks, trufflehog, GitHub secret scanning | Detect credentials in code and history. |
| Threat model | **Modeling** | STRIDE worksheets, threat-diff tools | Derive tests from threats (§4). |
| Fuzzing | **Fuzz** | project-specific fuzzers, AFL/libFuzz targets | Crash and input-handling resistance on parsers. |

Tooling finds classes of problems; it does not replace reasoning about *this* system's threats. A clean SAST
run is a floor, not a verdict (`security-08`, `security-12`).

## 7. Where Security Tests Live

- **Functional layer (primary).** Authn/authz, object-level authorization, injection and validation tests are
  functional tests: they drive the real entry point with hostile input and assert the refusal. This is where
  most security testing belongs — fast, deterministic, in the normal gate.
- **Build/CI.** SAST, SCA and secret scanning run as pipeline gates; a high/critical finding blocks merge or
  release with a documented exception.
- **Component layer.** Client-side concerns (XSS rendering, CSP, safe defaults) are component tests.
- **E2E layer (smoke).** A minimal set of abuse journeys (login brute-force refusal, cross-tenant access
  refusal) as a deployment gate.
- **DAST** runs against a sandboxed deployment, never production (`security-11`).

## 8. Coverage Expectations

| Context | Guideline |
| --- | --- |
| New endpoint or handler | Authn/authz tested (allow + deny); object-level authorization tested; input treated as untrusted. |
| New dependency | SCA clean, or an approved, documented exception for the finding. |
| Change to auth, sessions, payments, PII | Threat model refreshed; security regression suite extended; no coverage decrease. |
| New secret or credential | Secret scanning covers it; no secret in code, logs or fixtures. |
| Existing feature being modified | Security tests for the changed behaviour; do not regress existing ones. |

## 9. Security Test Smells

| Smell | Why it is a problem | Fix |
| --- | --- | --- |
| **Testing only the happy path** | Proves the feature works for an honest user, not that it fails safely. | Always test the denied path (401/403/refusal). |
| **Relying on a single scanner** | SAST/DAST/SCA each see a slice; none sees the whole system. | Layer tools plus threat-driven manual tests. |
| **Disabling a rule to get green** | Hides the vulnerability; the gap reaches production. | Fix or escalate with documented risk acceptance (`security-12`). |
| **Attacking production or third parties** | Risky, unethical, often illegal. | Sandboxed targets and controlled payloads (`security-11`). |
| **Secrets in fixtures or logs** | Leaks credentials; poisons the repo history. | Scan; rotate; never commit; test that errors do not leak. |
| **Security tested only at E2E** | Slow, expensive, blocks releases. | Move authn/authz and injection tests down to functional. |
| **No threat model** | Testing is random; the highest-risk paths go untested. | Spend the short §4 pass before writing tests. |
| **Averages/percentiles ignored for DoS** | A service can be "up" and still exhausted. | Test rate limits and resource ceilings under load. |

## 10. Quick Reference Checklist

* [ ] A threat model exists for the change (assets, entry points, trust boundaries, threats)
* [ ] Authentication tested: missing, invalid, expired credentials rejected; allowed path works
* [ ] Object-level authorization tested: cross-user/cross-tenant access refused
* [ ] External input treated as untrusted; injection classes tested against real sinks
* [ ] XSS, path traversal, SSRF and mass assignment covered where the stack allows them
* [ ] No secrets in code, logs, error messages, fixtures or version control
* [ ] Approved crypto and TLS; no invented primitives
* [ ] Dependencies scanned (SCA); high/critical findings block or carry an approved exception
* [ ] Rate limiting, brute-force protection and resource limits tested
* [ ] Security tests placed at the right layer (functional for authn/authz and injection)
* [ ] No attack run against production or third parties
* [ ] Unfixable findings escalated with documented risk acceptance, not closed silently

## Changelog

- **1.0.1 (2026-12-28)** — added the spec `name`/`description` frontmatter (agentskills.io best practices); guideline text unchanged.
- **1.0.0 (2026-12-28)** — initial portable guideline: OWASP WSTG/ASVS foundation, threat-model-first process,
  twelve keyed rules, layer placement and coverage tables.

## Further Reading

- [OWASP Web Security Testing Guide](https://www.owasp.org/www-project-web-security-testing-guide/) (v4.2)
- [OWASP Application Security Verification Standard](https://owasp.org/www-project-application-security-verification-standard/) (5.0.0, 30 May 2025)
- [OWASP Top Ten](https://owasp.org/www-project-top-ten/) — risk-awareness layer
- Dafydd Stuttard & Marcus Pinto, *The Web Application Hacker's Handbook*, 2nd ed. (Wiley, 2011)
- Adam Shostack, *Threat Modeling: Designing for Security* (Wiley, 2014)
- Ross Anderson, *Security Engineering*, 3rd ed. (Wiley, 2020) — [free chapters](https://www.cl.cam.ac.uk/~rja14/book.html)
- [OWASP ZAP](https://www.zaproxy.org/) · [Burp Suite](https://portswigger.net/burp) · [Semgrep](https://semgrep.dev/) · [Trivy](https://trivy.dev/) · [gitleaks](https://github.com/gitleaks/gitleaks)
- [Functional Testing Guidelines](functional.md) — where authn/authz and injection tests live
- [E2E Testing Guidelines](e2e.md) — where abuse-case smoke journeys live