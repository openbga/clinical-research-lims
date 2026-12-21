---
date: 2026-12-20
type: added
impact: high
title: Read study visits with API tokens
---
Administrators can issue staff tokens so laboratory systems can check visits, expected containers and storage locations.

## Technical notes

Run migrations before upgrading the web service. Forward the Authorization header over HTTPS and exclude it from logs.
