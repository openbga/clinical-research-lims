---
date: 2026-12-21
type: added
impact: low
title: Check that every requirement passed
---
Scripts can now flag failed test runs, incomplete results and requirements with no tests.

## Technical notes

Run python manage.py requirement_report --check test-results/run.json to print the report and return a nonzero exit code if the check fails.
