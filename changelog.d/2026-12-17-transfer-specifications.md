---
date: 2026-12-17
type: added
impact: medium
title: Check sponsor specifications after a restore
---
Database operators can detect changes to sponsor mappings and transfer preparation records even when the CSV files match.

## Technical notes

Add `--include-specifications` to `python manage.py transfer_inventory` before backup and again with `--check FILE` on the isolated restore. Omit this option for older inventories.
