---
date: 2026-12-17
type: added
impact: medium
title: Check sponsor transfer history after a restore
---
Database operators can compare recorded handoffs, voids and sponsor replies with the source database after a restore.

## Technical notes

Use `python manage.py transfer_inventory --include-events` before backup and `python manage.py transfer_inventory --include-events --check FILE` on the isolated restore. Omit `--include-events` for existing inventories that cover only files.
