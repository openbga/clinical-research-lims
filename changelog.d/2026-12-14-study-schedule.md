---
date: 2026-12-14
type: added
impact: high
title: Plan visits for a coded study
area: Studies
link: study-list
highlight: true
---
Create a study and assign its sites and staff. Publish the visit schedule with a window and specimen requirements for each time point. Register participants by code. An amendment changes the schedule for new visits while existing visits keep their protocol version.

Record a missed or cancelled visit with a reason before dispatch. The dashboard shows your studies and the first five visits awaiting dispatch.

## Technical notes

The first release uses Python 3.14, Django 5.2 and PostgreSQL 17. Apply the migrations and collect static files before setup. Run setup_lab to initialize a laboratory, or use seed_demo in a separate database for evaluation. The optional daily reset job is destructive and belongs only on the demonstration database.
