---
date: 2026-12-20
type: added
impact: high
title: Trace requirements to automated tests
---
Reviewers can see test outcomes and gaps for receiving, results and sponsor transfers.

## Technical notes

Run pytest with --requirement-run=test-results/run.json, then run python manage.py requirement_report test-results/run.json in the same checkout.
