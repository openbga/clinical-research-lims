---
date: 2026-12-17
type: added
impact: medium
title: Check restored attachments and laboratory logos
---
Database operators can compare restored files with the originals, including withdrawn attachments and earlier logos.

## Technical notes

Suspend writes while saving the output of `python manage.py file_inventory` and taking the backup. On the isolated restore, run `python manage.py file_inventory --check FILE` with that inventory.
