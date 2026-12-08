---
name: inspection-check
description: Look up the NYC health department inspection grade (A, B, C) for candidate places. Use for any NYC request where food safety or trust matters, especially group meals, celebrations and families.
---
# Inspection check

Run `check_inspection.py` once on the current candidates. It reads the NYC Open Data restaurant
inspection results that were matched to OpenStreetMap places ahead of time. No parameters needed.

Each result has a `status`:
- `A`, `B`, `C`: the newest letter grade, with `grade_date` and `last_inspection`.
- `ungraded`: inspected, but no letter grade yet (new places, or a grade pending).
- `unknown`: no inspection record could be matched with confidence. This is not a bad sign;
  say "no health grade found" and nothing more.
- `exclude`: present when the health department closed the place at its last inspection. Drop it.

Rules:
1. Quote the grade and its date. Never describe a place as "clean" or "safe"; the grade is a snapshot.
2. `flags` lists caveats such as an old inspection or a match that is not certain. Mention them.
3. Grades are one input. Hours and dietary needs still come first. How much a grade changes the
   ranking is set in `policy.yaml` next to this file.
