---
date: 2026-12-15
type: added
impact: high
title: Compare sponsor acknowledgements with delivered transfers
area: Sponsor transfers
link: transfer-list
---
Data managers and supervisors can find missing, unknown, duplicate and rejected releases and record how they resolved each comparison.

## Technical notes

Run migrations before serving this version. The transfers migration 0004 adds append-only comparisons, findings and reviews. Agree on the UTF-8 CSV header `transfer,release,status` with the sponsor. Include one reply per delivered release, up to 500 rows and 128 KiB. Keep the original acknowledgement externally. A comparison records a checksum and findings and leaves the final transfer response separate.
