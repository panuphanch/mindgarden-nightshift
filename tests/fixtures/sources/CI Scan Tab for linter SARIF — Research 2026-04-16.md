---
up:
  - "[[Static Analysis Tooling]]"
collection:
  - "[[AI Engineer]]"
related:
  - "[[CI Pipeline Practices]]"
created: "2026-04-17"
rank: 3
---

## What It Is

The Scans tab in the hosted CI provider ingests SARIF output from static-analysis tools
so warnings appear as first-class code findings.

## Why It Matters

Shifts lint/analysis output out of the raw build log and into a reviewable surface
alongside test results.

## Key Findings

- SARIF 2.1.0 is the accepted schema.
- Advanced Security must be enabled at the project level.
- Incremental publishing is not documented here — open question.

## Sources

- [Docs](https://example.invalid/ci-scans)

#garden/plant
