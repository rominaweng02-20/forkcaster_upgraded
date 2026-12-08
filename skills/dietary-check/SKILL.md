---
name: dietary-check
description: Check candidate places against the group's dietary needs (vegetarian, vegan, halal, kosher, gluten-free). Use whenever anyone in the group has a dietary restriction or preference, or the user asks for a diet-friendly place.
---
# Dietary check

Run `check_diet.py` once on the current candidates.

Parameters (optional if the brief already lists `dietary_needs`):
- `needs`: list such as `["vegetarian", "gluten_free"]`.

Each place gets an `overall` status, the weakest across all needs, with `evidence` per need:
- `confirmed`: an explicit OpenStreetMap diet tag says yes. Safe to state as a fact.
- `limited`: tagged as having some options. Say "some options".
- `inferred`: no tag, but the cuisine or name suggests it. Say "likely" and why.
- `unknown`: nothing in the data. Say it could not be confirmed and suggest calling ahead.
- `conflict`: tagged as not meeting the need. Remove it.

Rules:
1. Dietary needs are hard constraints. Never recommend a `conflict` place.
2. Never describe `unknown` or `inferred` as confirmed. Most places have no diet tags at all, so
   expect many `unknown`. Rank confirmed first, then limited, then inferred, then unknown.
3. For allergies, which are safety-critical, treat everything except `confirmed` as unverified and
   tell the user to check with the restaurant directly.
