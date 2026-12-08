---
name: menu-evidence
description: Read a restaurant's own website for what the map data lacks - dietary options, outdoor seating, private dining or large-group policies, and the vibe (romantic, cozy, lively, quiet, live music). Also returns the site's own one-line description. Use for the few best candidates when a dietary need, outdoor seating or a big group is not confirmed by the map.
---
# Menu evidence

Run `find_evidence.py` once. It fetches the website of each place you name (at most 8) and returns
the sentences that mention each topic, with the page address.

Parameters:
- `ids`: the candidate ids to check (the best few; places without a website are skipped).
- `topics`: any of `vegetarian`, `vegan`, `gluten_free`, `halal`, `kosher`, `outdoor`, `groups`, `romantic`,
  `cozy`, `lively`, `quiet`, `live_music`. Use the ones your assignment names. An empty list still returns each
  site's own description.

Each result has `evidence`, a map from topic to quotes. A topic with no quotes means nothing was
found on the pages read. That is not the same as "no". Say "not mentioned on its website".

Resources: `references/evidence-guide.md` explains each topic and how to word findings. Read it with
`read_skill_resource` before you describe what you found.
