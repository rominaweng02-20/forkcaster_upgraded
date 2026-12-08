---
name: hours-check
description: Check whether candidate places are open at the group's date and time, for the whole visit. Use whenever the request names a day or time (tonight, Friday 7pm, Sunday brunch, late night) or asks if a place is open.
---
# Hours check

Run `check_hours.py` once on the current candidates. It reads the OpenStreetMap `opening_hours` tag.

Parameters (all optional if the brief already has them):
- `when`: local date and time as `YYYY-MM-DDTHH:MM`, for example `2026-12-04T19:00`.
- `duration_hours`: how long the group will stay. Default 2.

Each result has a `status`:
- `open`: open at the start and for the whole visit. `closes_at` says when.
- `closes_during_visit`: open when you arrive but closes before you leave. Say when it closes.
- `closed`: not open at the start time. Drop it from the shortlist.
- `unknown`: the data has no usable hours. Never present it as open. Say "hours not listed,
  call ahead to confirm". Keep it only if too few places are confirmed open.

Rules:
1. If no date or time is known, ask the user for it instead of guessing.
2. Prefer `open` places. Mention `unknown` honestly. Quote the `opening_hours` text as evidence.
3. Holiday hours (public holidays) are not checked. For holidays, advise calling ahead.
