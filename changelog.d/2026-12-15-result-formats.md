---
date: 2026-12-15
type: added
impact: high
title: Record qualitative and coded results
area: Results
link: result-list
---
Set a result format for each protocol test. Analysts can enter or import numbers, short observations and study-defined codes together.

## Technical notes

Run the studies and results migrations. Existing requirements and results remain numeric.
Drain all older application instances before creating requirements with the new formats.
Older versions cannot read these observations. Once they are in use, keep all instances on
a compatible version.

The import header and sponsor file layout are unchanged. Leave the unit empty for qualitative
and coded results. Agree on code meanings with the sponsor and read codes as text to keep
leading zeros.
