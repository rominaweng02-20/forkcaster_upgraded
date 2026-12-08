---
name: occasion-scoring
description: Rank candidate places for an occasion (date night, birthday, group meal, anniversary, milestone, family, work session, rainy day) with a weighted 0-100 score and a confidence value. Use after places have been found, to decide which fit the occasion best.
---
# Occasion scoring

The weights, rules and occasions all live in `profiles.yaml` next to this file. Nothing is hardcoded in code.

Run `score.py` once on the current candidates.

Parameters (optional if the brief already has them):
- `occasions`: one or more occasion names. The script reads them from `profiles.yaml` in this folder
  and, if a name is unknown, replies with `valid_occasions`. Use one of those.
- `party_size`, `duration_hours`, `is_rainy`.
- `limit`: how many ranked places to return. Default 12.

How to read each result:
- `score` (0-100): matched criteria earn full weight. Criteria with missing data earn half credit,
  so a score is not a promise.
- `confidence` (0-1): the share of criteria that had real data. Low confidence means the ranking
  rests mostly on distance and place type.
- `matched`, `missed`, `unknown`: which criteria were met, failed, or could not be checked.

Rules:
1. Explain a recommendation using `matched` and `missed`. Do not claim a feature that is only in `unknown`.
2. Most places have no Wi-Fi, capacity or reservation tags in OpenStreetMap. When many results show
   low confidence, say so and suggest calling ahead for celebrations.
3. This ranks fit only. Hours and dietary needs are separate checks and take priority over score.
