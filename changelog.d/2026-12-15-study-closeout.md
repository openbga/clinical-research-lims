---
date: 2026-12-15
type: added
impact: high
title: Check and lock a study
area: Studies
link: study-list
---
Study managers and supervisors can check outstanding work and lock study records. Supervisors can record an approved reopening for corrections.

## Technical notes

Run migrations before deployment. The studies migration adds a revision counter and protected closeout history. Finish replacing older application instances and open a fresh checklist before locking a study. If you roll back to an earlier version, keep study writes paused until all running instances can enforce locks.
