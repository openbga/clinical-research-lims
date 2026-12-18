---
date: 2026-12-17
type: added
impact: medium
title: Check specimen history after a restore
---
Database operators can detect changes to manifests, aliquot links, custody events and discrepancies even when record counts match.

## Technical notes

Before backup, run `python manage.py specimen_inventory > source-specimens.json` while writes are suspended. On the isolated restore, run `python manage.py specimen_inventory --check source-specimens.json`. Protect the inventory with the backup.
