---
date: 2026-12-17
type: added
impact: medium
title: Check sponsor row links after a restore
---
Database operators can detect changed links to results and earlier deliveries even when the sponsor CSV stays identical.

## Technical notes

Add `--include-row-links` to `python manage.py transfer_inventory` before backup and again with `--check FILE` on the isolated restore. Omit this option when checking older inventories.
