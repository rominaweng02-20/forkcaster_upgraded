# ForkCaster

**ForkCaster is an NYC dining agent that finds a place that works for everyone at the table (a rebuild of my Project 1 chatbot).** ForkCaster coordinates saved diner profiles, asks clarifying questions when requests are ambiguous, and learns from ratings and feedback across sessions. Before making recommendations, it verifies its shortlist against restaurant health inspections, operating hours, and restaurants' own websites to deliver personalized, well-informed dining suggestions.

**Link:** https://forkcaster-v2-708411086094.europe-west1.run.app/

**Video Demo:** 

## Project description

**Who it is for.** Anyone who loves sharing a meal but feels overwhelmed by New York's endless restaurant options and wants to find a spot that fits everyone at the table. You build a profile for yourself and for the friends you eat with (likes, dietary needs, vibe). Your ratings and feedback are saved across sessions, so later recommendations fit your group better.

**What it reads and writes.** Three read-only SQLite files built from OpenStreetMap, NYC restaurant inspection results and NYC outdoor dining records, plus restaurants' own websites. It writes only your profiles, ratings and memory notes.

---

## Tasks: three things for the grader to try

Start on the home page. Under **Who are you?** click **This is me** on a saved demo profile, or build out your own profile, then click **Start planning**. Leave **Who's joining you?** unticked for now. You can add a saved profile to your table at any time, either by ticking them under **Who's joining you?** or by typing it, for example `I'm dining with Jude`.

### Task 1: Plan a dinner, add a dining companion, then rate a place

1. Type: `Dinner near East Village friday at 7pm` and press Send.
2. **You should see:** a shortlist of numbered cards, each with distance, a reason it fits, whether it is open at that time (with the listed hours), a dietary line covering everyone at the table, and a health-inspection grade. A "Your taste" line appears only on places similar to something a profile has rated. Numbered pins appear on the map.
3. Type: `Give me more options, I'm dining with Jude` (use the name of another saved profile). **You should see** different places, "Added Jude to your table." under the chat, Jude ticked under **Who's joining you?** and shown in the **Dining with** card on the right. The new picks account for Jude's diet and tastes too.
4. Pick a place you have been to. On its card, click **Rate this place**, set a score from 1 to 10 and save. **You should see** a "Saved … /10. Future plans will use it." message and the place added to **Your ranked list** on the right. Later searches use that rating in the "Your taste" line on similar places.

### Task 2: Pick a cuisine, check the details, then change plans

You want dinner on the Upper West Side and only have a vague idea.

1. Type: `Find me somewhere to eat on the Upper West Side today at 7pm`. **You should see** ForkCaster ask what you are in the mood for, with tappable choices, instead of guessing. You can select **Surprise me, anything works** which will output a list of recommendations (tailored to your preferences). 
2. Type: `I'd like sushi`. **You should see** a shortlist of sushi places.
3. Type: `Which of these offer miso soup?` **You should see** an answer that covers the listed places, based on their websites: which ones mention it versus not and a plain "could not check" for any site that could not be read.
4. On one card, click **Ask about it** and ask `Is it open late?` **You should see** an answer about that place only, from its listed data, and "not listed" when the data is not available.
5. Type: `Actually, any burger places near West Village Monday at 1pm?` **You should see** Recommendations that either offer burgers (as the search widens) or restaurants with similar cuisine (ex. American). 

### Task 3: See how it decides, and watch it learn

1. Type: `How do you decide if a place is good for a date night?` **You should see** a formatted answer listing the criteria for that occasion.
2. Type: `Where does your data come from?` **You should see** OpenStreetMap and NYC Open Data, with their limits, as well as its ability to scan restaurant websites.
3. Type: `Dinner near Columbia tomorrow at 7pm, I prefer quiet places`. Then open **Behind the scenes** under the chat. **You should see** a shortlist, and a bar timeline of the agents: memory, gatekeeper, three scouts running at the same time, website reading, critic, writer and reviewer.
4. Type: `What do you remember about me?` **You should see** your saved preferences. Open **What ForkCaster remembers** to see notes grouped by type and a **Request history** timeline, then click **Forget** on a note to remove it.

---

## How it works

```
message ─► memory retrieval ─► gatekeeper (router)
                                   │ route = plan │ discuss │ about
                                   ▼
   plan:   candidates from offline OSM index
           ├─► phase 1: up to 3 scouts in parallel (logistics, atmosphere, food), each loads the skills for its job and runs their scripts
           ├─► code ranks ─► website reading (code, cached)
           ├─► phase 2: the scouts with something to look for reads the sites in parallel (atmosphere always, food for dietary needs, logistics for groups of 4+)
           ├─► critic re-checks every pick against raw data
           ├─► writer (one reason per place) ─► reviewer (may request one rewrite)
           └─► deterministic guards, then the answer is composed from data
   discuss: answers about places already shown (place facts, nearby search, website search)
   about:   answers about the system, the profiles and the memory
```

- The model decides what to ask, which skill to load and how to word reasons. Code computes hours, diet, distance, grades and scores, and prints every fact itself, so a reason cannot state a fact no tool returned.

## Concepts used and where they live

| Group | Concept | How it is used | Where |
|---|---|---|---|
| Multi-agent | Parallel fan-out | Scouts for food, atmosphere and logistics run at the same time with `asyncio.gather`, in two phases (before and after website reading) | `planner.py` |
| Multi-agent | Generator / critic | The writer drafts a reason per place, the reviewer checks it and gets one rewrite, and a code critic re-checks every pick against raw data | `planner.py` (`critic`, `Review`), `llm_agents.py` |
| Multi-agent | Router | The gatekeeper returns a structured route (plan, discuss or about) and code dispatches to that path | `llm_agents.py`, `planner.py` (`ParsedRequest.route`) |
| Memory and context | Memory across sessions | Typed note files per profile, an LLM picks the relevant ones from a manifest, a pass after each plan saves new ones, plus a request history | `memory_files.py`, `memory_layer.py` |
| Memory and context | Dreaming | A gated pass (24 hours and 5 plans since the last run) merges duplicates, fixes contradictions and makes dates absolute | `memory_layer.py` (`dream`), `app.py` |
| Coding agents | Dynamically loaded skills | Scouts see a skill catalog, load a skill's `SKILL.md` when needed, then run its bundled script as a subprocess | `skills/`, `skill_runtime.py`, `skills.py` |
| Tools and harnesses | Guardrails | Plain functions on the writer's output (health, cuisine and contrast claims, style, repeated wording) rewrite or flag a line before it is shown | `planner.py` (`enforce_*`, `style_objections`, `repeated_wording`) |

**Also used:**
- **Structured output:** agents return Pydantic models (`ParsedRequest`, `Writeup`, `Review`, `DiscussReply`, `MemorySelection`, `MemoryUpdates`). Files: `planner.py`, `llm_agents.py`, `memory_layer.py`.
- **RunContext / state:** a `RunState` object is passed to tools through `RunContextWrapper` and is hidden from the model. Files: `skill_runtime.py`, `skills.py`, `llm_agents.py`.
- **Dynamic instructions:** agent instructions are functions built for each run from the scout's jobs and the skill catalog, or from the shown places and the group. File: `llm_agents.py`.

## Run locally

```bash
uv sync
# data builders (inputs go in data/: an OSM New York State .osm.pbf, the DOHMH inspection CSV, the Dining Out NYC CSV)
uv run scripts/build_osm_index.py
python3 scripts/build_inspections.py
python3 scripts/build_outdoor.py
gcloud auth application-default login          # the model runs on Vertex AI
uv run python app.py                           # http://127.0.0.1:8000
uv run pytest
```

## Data and attribution

- Map data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors (ODbL). Map tiles from OpenStreetMap.
- Health grades: [NYC Open Data](https://opendata.cityofnewyork.us/), DOHMH Restaurant Inspection Results.
- Outdoor seating: OpenStreetMap tags plus [NYC Open Data](https://opendata.cityofnewyork.us/), [Dining Out NYC Locations](https://data.cityofnewyork.us/d/fpeh-f7ci).
- Menu and vibe evidence: each restaurant's own website, read at planning time.
- Online fallback when the local index has no match: Nominatim (place names) and the Overpass API (nearby places), both OpenStreetMap services. Set `FORKCASTER_ONLINE_FALLBACK=0` to turn it off.
- Map display: [Leaflet](https://leafletjs.com/) (BSD-2-Clause), loaded from jsDelivr.
- Hours and dietary tags come from OSM and can be missing. ForkCaster marks dietary fit as confirmed, mentioned on a website, or only inferred, and says hours are "not listed" rather than guess.
