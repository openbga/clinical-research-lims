---
date: 2026-12-21
type: changed
impact: low
title: See why a requirement check failed
---
The check lists requirements with failed tests, incomplete results or no tests collected.

## Technical notes

requirement_report --check writes the affected IDs and any nonzero pytest exit code to standard error. The Markdown report stays on standard output.
