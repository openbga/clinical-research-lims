---
date: 2026-12-15
type: added
impact: low
title: Try a synthetic sponsor mapping
---
Check an invented sponsor mapping against three bundled result rows and reproduce the report from a source checkout.

## Technical notes

Run tools/submission_evaluation.py with Python 3.14 and a new output directory. Add --export to write the synthetic JSON after all checks pass. The command reads only bundled examples.
