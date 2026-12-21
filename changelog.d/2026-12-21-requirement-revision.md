---
date: 2026-12-21
type: added
impact: low
title: Check the commit in a requirement report
---
Scripts can reject test runs that recorded a different commit or local changes.

## Technical notes

Pass --expect-revision SHA to requirement_report with the full commit SHA. Add --check to require passing tests and complete requirement coverage.
