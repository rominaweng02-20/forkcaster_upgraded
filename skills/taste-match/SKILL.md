---
name: taste-match
description: Predict whether the group will like each candidate from the places its members rated before (1-10 ratings, like Beli). Use whenever the group has any past ratings.
---
# Taste match

Run `taste.py` once on the current candidates. No parameters needed. The group's past ratings come
with the request; the script compares each candidate to every place a member rated, by cuisine,
kind of place (pub, cafe, restaurant) and outdoor seating.

Each result has:
- `score`: -1 (likely to dislike) to +1 (likely to love), or `null` when no comparable place was rated.
- `because`: the rated place that drove the guess, who rated it and how much.
- `status`: `ok` or `no_history`. `no_history` is not a bad sign; it means nothing to compare with.

Rules:
1. Say "similar to X, which Sam rated 9/10". Never say the group "will" like a place; it is a guess.
2. Never invent ratings or a reason. If `because` is empty, say nothing about taste.
3. Taste is one input. Hours, dietary needs and health grades still come first. How many points the
   guess is worth is set in `ranking.yaml`; how similarity is judged is set in `taste.yaml`.


## When to say "like X"

A place only counts as similar to something the person rated when there is a real reason:
the same cuisine, the same specific kind (both pubs, both cafes), or something their own note
praised that this place also has ("amazing patio" and this place has outdoor seating).
Being near it, having a patio, or being the same meal only add to one of those; on their own
they do nothing, and neither does "both are restaurants". With no real reason the script
returns no history for that place, so no taste line is shown. Each line names its reasons.
All weights and note themes live in taste.yaml.
