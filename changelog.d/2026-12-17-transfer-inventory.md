---
date: 2026-12-17
type: added
impact: medium
title: Check frozen sponsor files after a restore
---
Database operators can verify that every frozen sponsor CSV matches the file in the source database.

## Technical notes

Suspend writes while saving the output of `python manage.py transfer_inventory` and taking the backup. On the isolated restore, run `python manage.py transfer_inventory --check FILE` with that inventory.
