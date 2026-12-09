"""Guards on the page itself: what the profile form asks for, and that no old element ids are left in the script."""

import re
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "index.html").read_text()


def test_only_the_name_is_required_when_building_a_profile():
    form = HTML[HTML.index('<form id="profile-form"'):HTML.index("</form>")]
    assert re.findall(r"<(?:input|select|textarea)[^>]*\brequired\b[^>]*>", form) == [
        '<input id="profile-name" required maxlength="60" placeholder="e.g. Romina" autocomplete="off">']


def test_budget_is_optional_and_skipped_by_default():
    select = HTML[HTML.index('<select id="budget">'):HTML.index("</select>", HTML.index('<select id="budget">'))]
    assert '<option value="Any" selected>Skip for now</option>' in select and select.count("selected") == 1
    assert "(optional)" in HTML[HTML.index('for="budget"'):HTML.index('for="budget"') + 120]


def test_all_three_ways_in_are_on_the_page():
    for ident in ("path-me", "path-friend", "gallery-me", "gallery-friends", "start-btn", "group-chips"):
        assert f'id="{ident}"' in HTML


def test_the_script_only_uses_ids_that_exist():
    script = HTML[HTML.index("<script>"):]
    ids = set(re.findall(r'id="([^"]+)"', HTML[:HTML.index("<script>")]))
    used = set(re.findall(r'\$\("([^"]+)"\)', script))
    assert used - ids == set(), f"script refers to missing ids: {used - ids}"


def test_a_saved_profile_can_be_edited_from_its_card():
    assert 'openEditor("edit", profile)' in HTML and 'method: editing ? "PUT" : "POST"' in HTML
    assert "Save changes" in HTML and "Edit profile" in HTML


def test_the_chat_explains_itself_and_has_no_mode_toggle():
    assert 'id="howto"' in HTML and "How to use ForkCaster" in HTML and 'id="examples"' in HTML
    assert "plan-mode" not in HTML and "classic chat" not in HTML.lower()
    assert 'Who are you dining with?' in HTML and 'id="add-friend-btn"' in HTML


def test_ranked_list_is_a_side_panel_and_memory_sits_at_the_bottom():
    assert HTML.index('class="panel side"') < HTML.index('id="my-memory"')
    assert HTML.index('id="messages"') < HTML.index('id="my-memory"')
    assert HTML.index('id="my-memory"') > HTML.index('id="my-list-items"')


def test_setup_is_three_sections_in_order_you_then_friends_then_start():
    screen = HTML[HTML.index('id="profile-screen"'):HTML.index('id="chat-screen"')]
    assert screen.index('id="step-1"') < screen.index('id="step-2"') < screen.index('id="step-3"')
    assert screen.index('id="gallery-me"') < screen.index('id="path-me"') < screen.index('id="step-2"')      # build-mine lives inside step 1
    assert screen.index('id="path-friend"') < screen.index('id="step-3"') and "(optional)" in screen        # add-a-friend lives inside step 2
    assert screen.index('id="start-btn"') > screen.index('id="step-3"')
    assert 'state("step-2", !me' in HTML                                                                      # friends wait until you are chosen


def test_friends_ticked_inside_the_chat_do_not_come_back_to_the_first_page():
    assert "pageFriends = new Set(friendIds)" in HTML and "friendIds = pageFriends" in HTML


def test_choosing_another_place_clears_the_rating_form():
    block = HTML[HTML.index('pick.addEventListener("change", () => {'):]
    block = block[:block.index("});")]
    assert 'noteInput.value = ""' in block and 'slider.value = "7.5"' in block and 'nameInput.value = ""' in block


def test_add_someone_opens_a_dialog_over_the_chat_not_the_setup_page():
    assert '<dialog id="profile-dialog">' in HTML and "showModal()" in HTML
    assert '$("add-friend-btn").addEventListener("click", () => openEditor("friend"))' in HTML
    assert HTML.index('<dialog id="profile-dialog">') > HTML.index('id="chat-screen"')      # outside both screens, so it shows from either


def test_ratings_are_cards_with_rank_score_and_bar():
    for cls in ("rank-card", "rank-num", "rank-score", "rank-bar"):
        assert cls in HTML


def test_the_current_profile_is_shown_in_the_side_panel_above_the_ranked_list():
    assert HTML.index('id="me-card"') < HTML.index('id="my-list-items"')
    assert HTML.index('class="panel side"') < HTML.index('id="me-card"')
    assert "renderMyProfile()" in HTML and 'openEditor("edit", selectedProfile)' in HTML


def test_recommendations_are_cards_that_open_google_maps_and_sit_on_a_map():
    assert "function placeCard" in HTML and "view.cards" in HTML
    assert "Open in Google Maps" in HTML and "window.open" not in HTML       # the card no longer redirects; its link does
    assert 'id="map-card"' in HTML and HTML.index('id="me-card"') < HTML.index('id="map-card"') < HTML.index('id="my-list-items"')
    assert "leaflet" in HTML.lower() and "tile.openstreetmap.org" in HTML       # the same OpenStreetMap data the places come from
    assert "if (!window.L)" in HTML                                           # offline: cards still work, map says it cannot load


def test_clicking_a_card_lets_you_rate_it_or_ask_about_it():
    assert "function selectCard" in HTML and "rateFromCard" in HTML and "askAboutCard" in HTML
    assert 'id="ask-chip"' in HTML and "About ${asked}: ${text}" in HTML       # the next question is about that place
    assert "addFeedbackForm(shown)" not in HTML                                 # the rating form no longer pops up unasked
    assert "preselect" in HTML


def test_the_health_row_has_a_grade_badge_and_no_icon():
    assert 'fact("🧼"' not in HTML and 'fact("", "", "")' in HTML


def test_the_map_needs_no_api_key():
    assert "cartocdn" not in HTML and "googleapis" not in HTML and "apikey" not in HTML.lower() and "access_token" not in HTML


def test_nobody_is_preselected_on_load_and_switching_profile_starts_the_choice_again():
    assert "localStorage.getItem(ME_KEY)" not in HTML and "forkcaster.me" not in HTML
    block = HTML[HTML.index("function backToProfiles()"):]
    assert "meId = null;" in block[:block.index("\n    }")]


def test_the_page_starts_with_a_short_description_of_what_the_agent_does():
    screen = HTML[HTML.index('id="profile-screen"'):HTML.index('id="step-1"')]
    assert "What ForkCaster does" in screen and screen.index("What ForkCaster does") < screen.index("Let's set up your table")


def test_tool_calls_and_the_fanout_live_in_a_section_below_the_memory_panel():
    assert HTML.index('id="my-memory"') < HTML.index('id="my-trace"') < HTML.index("</main>")
    assert "addTrace(text, data)" in HTML and "renderFanout" in HTML and "fan-bar" in HTML
    assert 'insertBefore(tool' not in HTML                                  # tool calls no longer sit between the chat bubbles


def test_the_profile_card_is_compact_label_and_value_share_a_line():
    block = HTML[HTML.index("function renderMyProfile()"):HTML.index("function updateWho()")]
    assert "me-grid" in block and "me-top" in block and '"Edit"' in block        # name and Edit on one row; two-column facts
    assert "me-label" in HTML and "grid-template-columns: auto 1fr" in HTML


def test_every_profile_has_an_avatar_and_its_own_color():
    assert "function look(profile)" in HTML and "PALETTE" in HTML and "AVATARS" in HTML
    assert "avatarEl(profile, \"md\")" in HTML and "avatarEl(p, \"lg\", true)" in HTML and "avatarEl(p, \"sm\")" in HTML   # cards, chat card, chips
    assert 'id="avatar-picker"' in HTML and "avatar: editorAvatar" in HTML


def test_the_chat_profile_has_a_gently_animated_avatar_with_the_details_to_its_right():
    block = HTML[HTML.index("function renderMyProfile()"):HTML.index("function updateWho()")]
    assert block.index("avatarEl(p, \"lg\", true)") < block.index('el("div", "me-body")')
    assert "@keyframes av-bob" in HTML and "prefers-reduced-motion: reduce" in HTML      # motion is optional


def test_the_page_and_the_server_offer_the_same_avatars():
    import re, memory
    page = re.search(r"const AVATARS = \[(.*?)\];", HTML).group(1)
    assert re.findall(r'"([^"]+)"', page) == memory.AVATARS


def test_looks_are_unique_per_profile_and_stable_when_someone_is_added():
    assert "function assignLooks" in HTML and "takenColor" in HTML and "takenEmoji" in HTML
    assert "assignLooks(allProfiles)" in HTML
    assert "created_at" in HTML[HTML.index("function assignLooks"):HTML.index("function look(profile)")]      # oldest choose first


def test_the_hash_never_gives_a_negative_index():
    assert ">> 3)" not in HTML.replace(">>> 3)", "")             # a signed shift of a large hash would pick no emoji at all


def test_behind_the_scenes_reads_like_an_activity_feed_with_expandable_work():
    block = HTML[HTML.index("function addTrace("):HTML.index("function clearTrace()")]
    assert '"Activity"' in block and "activity-feed" in block and "Show its work" in block and "agent step" in block
    assert "Tool calls (" not in HTML                                   # they are agent steps (some run tools), not all tool calls
    assert '"Arguments"' in block and '"Result"' in block


def test_the_fanout_is_a_timeline_of_bars_grouped_by_stage():
    assert "fan-bar" in HTML and "fan-track" in HTML and "renderFanout" in HTML
    assert "agents in parallel" in HTML

def test_explanations_are_formatted_with_bullets_and_bold_labels_without_innerhtml():
    assert "function renderRich(" in HTML and 'data.route === "about"' in HTML and "renderRich(loading, data.response)" in HTML
    body = HTML[HTML.index("function renderRich("):HTML.index("function addMessage(")]
    assert "innerHTML" not in body                                       # built from DOM nodes: nothing the model writes becomes markup
    assert '"ul"' in body and '"ol"' in body and '"strong"' in body
    assert ".msg.rich" in HTML


def test_the_about_agent_is_told_how_to_format_its_answers():
    src = open(__import__("pathlib").Path(__file__).parent.parent / "llm_agents.py").read()
    assert "FORMAT (the page renders it)" in src and "**bold label**" in src


def test_the_side_panel_shows_the_tastes_of_everyone_ticked_as_dining_with():
    assert 'id="with-card"' in HTML and HTML.index('id="me-card"') < HTML.index('id="with-card"') < HTML.index('id="map-card"')
    body = HTML[HTML.index("function renderWithCard("):HTML.index("function updateWho(")]
    assert "friendIds.has(p.profile_id)" in body and "box.hidden = !people.length" in body     # nothing shown when nobody is ticked
    assert "Everyone must eat" not in body and "Shared likes" not in body and "with-table" not in HTML    # just each person's tastes
    assert "innerHTML" not in body
    assert "renderWithCard();" in HTML[HTML.index("function updateWho("):HTML.index("function renderGroupChips(")]   # follows every tick


def test_remembered_notes_are_grouped_by_kind_as_cards_with_a_forget_button():
    body = HTML[HTML.index("async function loadMemory("):HTML.index("async function loadMemory(") + 9000]
    for label in ("About you", "Preferences and rules", "Request history"):
        assert label in body
    assert "mem-card" in body and "mem-forget" in body and "renderRich(body, m.text" in body and "innerHTML" not in body
    assert "[${m.type}]" not in body                                      # no more raw "[type] name: text" lines


def test_past_outings_became_a_request_history_and_the_ask_about_prompt_is_compact():
    assert "Request history" in HTML and "Past outings" not in HTML
    assert "newest request first" in HTML
    card = HTML[HTML.index("function askAboutCard("):HTML.index("function renderShortlist(")]
    assert "Quick questions about" in card and "card.remove()" in card and '.msg.askcard").forEach(m => m.remove())' in card
    assert "Ask anything about ${name}" in HTML and "DEFAULT_PLACEHOLDER" in HTML                 # the input says what the question is about


def test_the_request_history_is_a_timeline_not_cards():
    body = HTML[HTML.index("async function loadMemory("):HTML.index("async function loadMemory(") + 7000]
    assert 'type === "project"' in body and '"tl-item"' in body and '"tl-date"' in body and "split(" in body
    assert ".tl-item::before" in HTML and "innerHTML" not in body


def test_questions_can_be_about_every_place_listed_for_the_search_not_only_the_latest_answer():
    merge = HTML[HTML.index("function mergeShown("):HTML.index("async function send()")]
    assert "seen_ids" in merge and "earlier: true" in merge and ".slice(0, 15)" in merge
    assert "lastShown = mergeShown(data.shown, data.request)" in HTML


def test_the_page_uses_the_tomato_and_pistachio_palette():
    root = HTML[HTML.index(":root {"):HTML.index("}", HTML.index(":root {"))]
    assert "--accent: #D63A1F" in root and "--bg: #FFF6E5" in root and "--ink: #3B1F1A" in root
    for teal in ("#0f766e", "#115e59", "#e5efed", "#eef4ff"):               # the old teal-and-blue look is gone
        assert teal not in HTML.lower()
    assert "rgba(15,118,110" not in HTML.replace(" ", "")


def test_the_title_says_nyc_next_to_the_name():
    assert '<h1>Fork<span>Caster</span><small class="nyc">NYC</small></h1>' in HTML


def test_the_title_lines_up_with_the_setup_card_and_the_chat_layout():
    assert '<div id="app" class="setup">' in HTML and "#app.setup header { max-width: 900px" in HTML
    assert 'classList.remove("setup")' in HTML and 'classList.add("setup")' in HTML       # the chat screen is wider: the title follows it


def test_a_friend_named_in_a_message_is_ticked_on_the_page():
    assert "data.added_profiles" in HTML and "friendIds.add(p.id)" in HTML and "renderGroupChips()" in HTML


def test_an_unknown_name_gets_a_create_profile_button_that_opens_the_friend_editor():
    assert "new_profile_names" in HTML and "Create a profile for" in HTML and 'openEditor("friend", { name: n })' in HTML


def test_profiles_are_listed_oldest_first():
    block = HTML[HTML.index("async function loadProfiles"):HTML.index("async function loadProfiles") + 1500]
    assert ".sort(" in block and "created_at" in block


def test_profiles_are_retried_while_the_server_wakes_up():
    html = open("index.html", encoding="utf-8").read()
    body = html[html.index("async function loadProfiles"):html.index("function openEditor")]
    assert "Waking up the server" in body and "for (let attempt" in body
