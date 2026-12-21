---
date: 2026-12-21
type: changed
impact: low
title: Review requirement coverage by workflow
---
The report counts requirements by workflow so reviewers can spot failed tests, incomplete runs and gaps in coverage.

## Technical notes

The requirement_report command reads existing run files. Each requirement counts once, even when several tests cover it.
