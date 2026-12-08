# ForkCaster: Finding the Right Place for the Right Moment

User story: 
As someone who absolutely loves sharing a meal with others but has consistently gotten overwhelmed with the exhaustive number of options in New York, I want to sort through countless restaurant options and determine where to eat so that the meal option selected best accommodates to my group's needs and preferences. I'd like to be able to provide feedback on past meals and group profiles to better curate recommendations for future group hangouts. 


Design: 
System Architecture

User/ Frontend: a user can send in requests, see displayed restaurants, and select or build profiles

Clarifying questions are asked by our Planner when the neighborhood or time is missing, the party size is unknown, or the request is too vague. The agent retrieves memory before enabling our Gatekeeper Agent. 

Gatekeeper Agent: converts the message into a structured request and routes it in one of three paths
- Planning: Which is our research pipeline that investigates restaurant recommendations
- Discussion: Addresses questions about places that have already been shown
- About: Helps the user understand how our agent works, what profiles it has, and what it remembers

When the requests involve "Planning", the Planner code will start up to three specialised scouts to work in parallel for a Phase 1 Research:
Food Scout: checks for dietary compatibility and matches in taste against the OSM index and ratings DB
Atmosphere Scout: does an occasion and ambiance scoring and also uses the New York City Outdoor Seating Data to do so
Logistics Scout: investigates opening hours, health inspection grades by looking at the OSM data and NYC Restaurant Inspections data

Each scout will return with findings to the orchestrator which will combine them together using a deterministic ranking code to select candidates for restaurant recommendations. 

For the top-ranked places (up to 16 with a website), our agent uses a menu-evidence skill for Phase 2 of research, to understand and investigate further the website of restaurants for menu details, group seating, dietary restrictions, etc. 

After ranking and website research, the code critic will evaluate the available evidence. 

We have a writer agent that develops the recommendations by including a reasoning per each restaurant suggested and the reviewer (critic) agent will evaluate the generated response, checking against hard constraints or identifying any unsupported claims and asking for a rewrite from the Writer (gets exactly one chance to rewrite). 

Finally we have Code-Based output guards that check any health claims, cuisine mismatches, style objections and repeated wording. 


Data Sources (Used by Agents):
My SQLite Databases include:
Open Street Map Data: nyc_places.sqlite, reading in restaurant and location information
NYC Restaurant Health Inspection Data: nyc_inspections.sqlite, reading in inspection grades and safety information
NYC Outdoor Seating: nyc_outdoor.sqlite, reading in outdoor seating availability

Additionally: 
Restaurant Websites: code fetches and caches restaurant websites (up to 16) for the scouts to read for additional insight
Ratings SQLite & Profile Database: reads in previous ratings per profile and any additional feedback. The user can write new ratings and notes which will be saved across sessions to be retrieved in the future.
Profile Memory Folders: contains their dietary preferences, tastes, and any additional historical feedback. It is extracted from memories


Evaluation: 
To check the agent against the user story, I first make sure that the recommendations are correct using deterministic pytest checks that cover guards, hours, dietary, taste logic, planner execution, and memory. I would like to use ratings and user feedback as gold labels to check that the recommendations are "good", but with not enough ratings, this was not built yet. 

If we wanted to source sample tests to judge the behavior of the agent, I'd try to source them from past user requests or manually find insight about specific places where we know the right answer, using those checks to determine whether insights pass or fail. To evaluate a "good recommendation", we can build a gold label using additional data on ratings and feedback to keep fine-tuning "good recommendations".

Token cost:
| Plan | Model Requests |
|---|---|
| Memory and Gatekeeper | 2 to 3 |
| Scouts (Stage 1: up to 3 in parallel) | 9 to 12 |
| Scouts (Stage 2: website reading) | 4 to 6 |
| Writer and reviewer | 2 to 3 |
| Memory Update | 1 |
| Plan Total | About 18 to 25 |
| Discuss or About the Agent | About 3 |

Based on the number of model requests, a Plan reads in about 35k to 60k input tokens and writes about 3 to 5k output tokens in total. Currently Gemini 3.5 Flash-Lite charges $0.30 per million input and $2.50 per million output so I'd estimate roughly 2 to 3 cents. 


Metrics: 
If I were to scale this agent chatbot to a larger number of users, I'd like to track across token used, cost per tasks, rewriting rates, website-read timeouts or failures, how many guards were triggered to understand writing errors, clarifying questions, number of times a user gets "no results", number of profiles per individuals, how often users press Forget, how many restaurants are ranked and how many ratings arrived from the recommended list.

Risks: 
I was least sure about the website reads (in stage 2 of the research), particularly extracting relevant information or making sure that the requests weren't too slow or failed. I was worried that restaurant websites may not all have menu pages nor could sometimes load slowly. I addressed this by allowing my code to fetch up to 16 sites at the same time using the specialist agent to read the results instead of all recommendations. If the website scan overall fails, the planner would note that menus were not checked and carry on without website evidence. In practice, the website text is just a "lead" to see if there are any explicit mentions across restaurant websites, but our agent should asks the user to confirm as information has not been fully validated. 

