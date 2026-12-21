---
date: 2026-12-21
type: added
impact: low
title: Detect missing tests in requirement reports
---
Scripts can flag a missing test even when another test passed for the same requirement.

## Technical notes

Pass --expect-links FILE to requirement_report to compare test cases and their requirement IDs with a saved pytest collection.
