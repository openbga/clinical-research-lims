---
date: 2026-12-17
type: added
impact: medium
title: Check result history after a restore
---
Database operators can detect changed values, recorded precision and review decisions even when record counts match.

## Technical notes

Before backup, run `python manage.py result_inventory > source-results.json` while writes are suspended. On the isolated restore, run `python manage.py result_inventory --check source-results.json`. Protect the inventory with the backup.
