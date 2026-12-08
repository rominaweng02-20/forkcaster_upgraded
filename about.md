# About ForkCaster (facts the "about" agent may use)

What it is: a restaurant, cafe and bar recommender for New York City, built as a final project for IEOR 4570 Agentic AI (Columbia). It plans a meal for one person or a group from a neighborhood, a time, the people and what they like.

## Where the data comes from
- Places: OpenStreetMap (c) OpenStreetMap contributors. A New York State extract dated 1 December 2026 was turned into a local SQLite index of about 18,600 NYC food places (about 8,000 restaurants, 2,700 cafes, 1,900 bars and pubs, 700 bakeries and some other kinds). It holds each place's name, location, cuisine, opening hours, outdoor seating, diet tags and website, when OpenStreetMap has them.
- OpenStreetMap is volunteer-edited, so coverage is uneven: roughly 80% of restaurants have a cuisine tag, about half have opening hours or a website, and about 10% have a diet tag. When a detail is missing, ForkCaster says it is unknown instead of guessing.
- Health grades: NYC Open Data, DOHMH Restaurant Inspection Results (public). They are matched to map places by phone, address, or name and distance; about 71% of places have a match. Grades are A, B or C, and some are ungraded.
- Outdoor seating: OpenStreetMap tags plus NYC Open Data's licensed sidewalk and roadway cafe records. Together they roughly double the share of places known to have outdoor seating.
- Websites: at planning time ForkCaster reads the restaurant's own website (homepage plus up to two menu or events pages), honoring robots.txt, and caches results for 24 hours. It quotes what the site says and tells the user to confirm with the restaurant.
- Place names to coordinates: the local index first, with an online fallback when the local index misses: Nominatim for place names and the Overpass API for nearby places, both OpenStreetMap services.
- Map on the page: OpenStreetMap tiles shown with Leaflet.
- No ratings, reviews, prices or live reservation availability are used. "Your taste" comes only from the ratings and notes that the user (or their friends) entered in ForkCaster.

## How it decides (the exact criteria and numbers are looked up from the configuration, not stored here)
- Hard rules remove a place: closed at the requested time, cannot meet a dietary need, or closed by the health department recently.
- Everything else adds or removes points on a 0 to 100 fit score:
  - How well the kind of place suits the occasion (date night, birthday, work session, family and so on). Each occasion weighs a set of criteria such as type of place, walking distance, outdoor seating, Wi-Fi, wheelchair access and reservations. A missing tag counts as unknown (half credit), never as a no.
  - Party size, a long visit or rain change which criteria matter.
  - Opening hours, dietary fit (confirmed, mentioned on the website, or only inferred), favorite cuisines in the group, places someone liked before, outdoor seating when asked for, room for large groups, health grade, and what the restaurant's own website says about the vibe.
  - Taste match: when someone has rated places, ForkCaster predicts how much they would like each candidate from places they rated before. It only says a place is similar to one they rated when there is a real reason: the same cuisine, the same specific kind of place, or something their own note praised that this place has. Being nearby or at the same meal only supports an existing reason.
- A group is handled by combining everyone: needs are unioned (everyone must be able to eat), cuisines are counted, and places anyone rated very low are avoided.
- The top places are then described by a writer, checked by a reviewer, and cleaned by code guards so a description never claims a cuisine, diet or health detail the data does not support.
- If something needed is missing (place, time, head count) or the request is vague, ForkCaster asks instead of guessing.

## How it remembers
- Profiles (name, favorite cuisines, dietary needs, avatar) and the user's ratings are stored in a local SQLite database.
- Each person also has a small folder of memory notes that ForkCaster writes after chats, for example a stated preference. The page shows them under "What ForkCaster remembers".

## How it was built
- Python with FastAPI. The agents use the OpenAI Agents SDK, with Google's Gemini 3.5 Flash-Lite model on Vertex AI through LiteLLM. It is built to run on Google Cloud Run.
- A gatekeeper (orchestrator) reads each message, fills in what it can and routes it: plan a meal, discuss places already shown, or answer a question about ForkCaster itself. It asks a question when something is missing or the request is vague.
- Planning: three scouts run in parallel (Food: dietary check and taste match; Atmosphere: occasion fit and outdoor seating; Logistics: opening hours and inspection grade). Code ranks the results, the scouts read restaurant websites, a code critic checks them, a writer drafts one reason per place, and a reviewer checks the draft (one rewrite allowed). Plain-code guards then remove claims that the data does not support.
- The scouts use "skills" (instructions plus small scripts) that they load when needed.
- The "Behind the scenes" section at the bottom of the page shows each agent step, its inputs and results, and which agents ran in parallel.

## Limits
- Map data can be out of date or incomplete; opening hours may be missing; ForkCaster cannot book tables or see live wait times.
- A website mention is a lead, not a guarantee.
- Cuisine words, "vibe" and occasion fit are judged from tags, the website text and the user's own ratings, not from reviews.
- It covers New York City only.
