---
date: 2026-12-18
type: added
impact: high
title: Sign each result release
area: Results
link: result-list
---
Administrators can require reviewers to sign each release with their password. The result history keeps every signed revision.

## Technical notes

Run migrations and retire older workers before enabling Result signatures in Security settings. Signing starts off except in the demo. Reopen pending review forms. Use the same version of result_inventory before and after a restore to compare signatures.
