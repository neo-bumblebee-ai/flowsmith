---
name: sql-quality
version: 0.1.0
description: Grain, SCD2, watermarks, and credit-limit checks.
---

# SQL quality

- Name the grain of every fact in the spec and enforce it.
- SCD2 ranges are half-open. `effective_to` of a version is the next `effective_from`. The current row has a null `effective_to`. Ranges must not overlap.
- Look up a surrogate key with the event timestamp, not "the current row", when the fact is historical.
- An incremental watermark is exclusive. A row whose timestamp equals the watermark is already loaded.
- Credit exposure may exceed the approved limit only when `over_limit_flag` is true. Otherwise quarantine the row.
- A late-arriving policy is parked and loaded once, then a second resolve is a no-op.
