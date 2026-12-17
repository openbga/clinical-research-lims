---
date: 2026-12-16
type: added
impact: medium
title: Compare database triggers after a restore
---
Operators can check whether a restored database preserves the triggers that protect study and account history.

## Technical notes

Save the output of `python manage.py trigger_inventory` before backup. On the isolated restore, run `python manage.py trigger_inventory --check FILE` with that inventory.
