"""Reading restaurant websites: finding evidence safely, and using it in the plan. No network."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

import planner
import site_evidence as se
from test_planner import FakeLLM, NEAR, build, names, parsed

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "menu-evidence" / "scripts" / "find_evidence.py"
CFG = se.config()


# ------------------------------------------------------------------ reading text

def test_page_text_skips_scripts_and_styles_and_keeps_links():
    text, links = se.read_page("<html><head><style>.x{}</style></head><body><script>var vegan=1</script>"
                               "<p>Hello <b>world</b></p><a href='/menu'>Our Menu</a></body></html>")
    assert "vegan" not in text and "Hello world" in text and links == [("/menu", "Our Menu")]


def test_only_same_site_menu_like_links_are_followed():
    links = [("/menu", "Menu"), ("https://other.com/menu", "x"), ("/about", "About us"), ("/private-events", "Events"),
             ("mailto:a@b.c", "mail"), ("/menu#top", "again")]
    got = se.related_pages("https://r.example/", links, CFG)
    assert got == ["https://r.example/menu", "https://r.example/private-events"]


# ------------------------------------------------------------------ finding evidence

def test_evidence_is_a_real_quote_and_negations_are_skipped():
    text = "We have vegan and gluten-free options. There are no vegetarian dishes after 10pm. Not halal."
    found = se.find_evidence(text, CFG)
    assert "vegan" in found and "gluten_free" in found
    assert "halal" not in found                           # "Not halal" is negated
    assert all(q in " ".join(text.split()) for quotes in found.values() for q in quotes)


def test_word_boundaries_and_snippet_limits():
    assert "vegetarian" not in se.find_evidence("Our nonvegetarian platter", CFG)
    many = " ".join(f"Item {i}: vegan taco." for i in range(10))
    assert len(se.find_evidence(many, CFG)["vegan"]) == CFG["max_snippets_per_topic"]


def test_groups_and_outdoor_topics():
    found = se.find_evidence("Book our private dining room. Enjoy the rooftop in summer.", CFG)
    assert "groups" in found and "outdoor" in found


# ------------------------------------------------------------------ safe fetching

@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "10.1.2.3", "192.168.0.5", "169.254.169.254", "::1"])
def test_private_addresses_are_refused(host):
    assert se._is_public(host) is False


def test_only_web_addresses_and_public_hosts_are_fetched(monkeypatch):
    monkeypatch.delenv("FORKCASTER_FIXTURE_DIR", raising=False)
    for bad in ("ftp://example.com/", "file:///etc/passwd", "http://localhost:8000/", "http://127.0.0.1/"):
        with pytest.raises(se.FetchError):
            se.http_get(bad, CFG)


def test_robots_txt_is_honored(monkeypatch):
    monkeypatch.delenv("FORKCASTER_FIXTURE_DIR", raising=False)
    monkeypatch.setattr(se, "http_get", lambda *a, **k: ("User-agent: *\nDisallow: /", "x"))
    assert se.allowed_by_robots("https://r.example/menu", CFG) is False
    def missing(*a, **k):
        raise se.FetchError("status 404")
    monkeypatch.setattr(se, "http_get", missing)
    assert se.allowed_by_robots("https://r.example/menu", CFG) is True


# ------------------------------------------------------------------ one site, with fixtures

@pytest.fixture()
def site(tmp_path, monkeypatch):
    pages = tmp_path / "pages"
    pages.mkdir()
    monkeypatch.setenv("FORKCASTER_FIXTURE_DIR", str(pages))
    monkeypatch.setenv("FORKCASTER_CACHE_DIR", str(tmp_path / "cache"))

    def add(host, html, path=""):
        name = f"{host}__{path.strip('/').replace('/', '_')}.html" if path else f"{host}.html"
        (pages / name).write_text(html)
    return add


def test_menu_page_is_followed_and_cached(site, tmp_path):
    site("r.example", "<p>Welcome</p><a href='/menu'>Menu</a>")
    site("r.example", "<li>Vegan burger with house fries</li><p>Private dining for groups of 20.</p>", "/menu")
    first = se.scan_site("https://r.example/", CFG)
    assert first["pages"] == ["https://r.example/", "https://r.example/menu"]
    assert first["evidence"]["vegan"][0]["url"] == "https://r.example/menu"
    for f in (tmp_path / "pages").iterdir():
        f.unlink()                                          # the site vanishes; the cache still answers
    assert se.scan_site("https://r.example/", CFG)["evidence"] == first["evidence"]


def test_a_failed_fetch_is_an_error_not_evidence(site):
    result = se.scan_site("https://missing.example/", CFG)
    assert result["error"] and result["evidence"] == {}


# ------------------------------------------------------------------ the skill script

def run_script(candidates, params, env):
    import os
    proc = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, env={**os.environ, **env},
                          input=json.dumps({"params": params, "candidates": candidates, "brief": {"dietary_needs": ["vegan"]}}))
    return json.loads(proc.stdout)


def test_script_reports_evidence_missing_sites_and_unknown_topics(site, tmp_path):
    site("a.example", "<p>Vegan options and a garden patio.</p>")
    env = {"FORKCASTER_FIXTURE_DIR": str(tmp_path / "pages"), "FORKCASTER_CACHE_DIR": str(tmp_path / "c2")}
    out = run_script([{"id": "a", "name": "A", "website": "https://a.example/"}, {"id": "b", "name": "B"}],
                     {"ids": ["a", "b"], "topics": ["vegan", "outdoor", "karaoke"]}, env)
    assert out["not_recognized"] == ["karaoke"] and out["summary"] == {"checked": 1, "with_evidence": 1, "no_website": 1, "errors": 0}
    by = {r["id"]: r for r in out["results"]}
    assert set(by["a"]["evidence"]) == {"vegan", "outdoor"} and by["b"]["error"] == "no website listed"


# ------------------------------------------------------------------ planner

def with_websites(sample, sites):
    return [(i, {**t, "website": sites[i]} if i in sites else t, la, lo) for i, t, la, lo in sample]


@pytest.fixture()
def planned(site, tmp_path, monkeypatch):
    sites = {"node/4": "https://nohours.example/", "node/6": "https://spice.example/", "node/1": "https://veg.example/"}
    build(tmp_path, monkeypatch, with_websites(NEAR, sites))
    monkeypatch.setenv("FORKCASTER_FIXTURE_DIR", str(tmp_path / "pages"))
    site("nohours.example", "<p>We offer vegetarian and gluten-free options, a lovely patio, and private dining for groups of up to 20.</p>")
    site("spice.example", "<p>Sorry, no vegan options here. Not halal.</p>")
    site("veg.example", "<p>Welcome to Open Veg Kitchen.</p>")


def go(llm):
    return asyncio.run(planner.plan("dinner", llm, {}))


def test_website_mentions_upgrade_unknown_diet_and_are_quoted(planned):
    result = go(FakeLLM(parsed(dietary_needs=["vegetarian"], wants_outdoor=True, party_size=8)))
    diner = next(p for p in result["recommendations"] if p["name"] == "No Hours Diner")
    assert diner["diet"]["overall"] == "menu"
    assert "the website mentions" in result["response"] and "nohours.example" in result["response"]
    assert "Groups: the website mentions" in result["response"]
    assert "Outdoor: the website mentions" in result["response"]


def test_note_says_how_many_mention_the_need_on_their_own_sites(planned):
    result = go(FakeLLM(parsed(dietary_needs=["gluten_free"])))
    assert any("mention it on their own websites" in n for n in result["notes"]), result["notes"]


def test_negated_mentions_stay_unknown(planned):
    result = go(FakeLLM(parsed(dietary_needs=["vegan"])))
    spice = next(p for p in result["recommendations"] if p["name"] == "Spice Hall")
    assert spice["diet"]["overall"] == "unknown"


def test_each_specialist_reads_the_sites_for_its_own_topics(planned):
    llm = FakeLLM(parsed(dietary_needs=["vegetarian"], wants_outdoor=True, party_size=8))
    result = go(llm)
    by = {s["scout"]: s for s in result["scouts"]}
    assert {"evidence_food", "evidence_atmosphere", "evidence_logistics"} <= set(by)
    assert by["evidence_food"]["specialist"] == "food" and by["evidence_logistics"]["specialist"] == "logistics"
    assert all(by[k]["skills_loaded"] == ["menu-evidence"] and not by[k]["fallback"] for k in by if k.startswith("evidence_"))


def test_a_specialist_with_nothing_to_look_for_reads_no_websites(planned):
    llm = FakeLLM(parsed(dietary_needs=[], party_size=2, occasions=["date_night"], meal="dinner"))
    go(llm)
    assert "evidence_food" not in llm.scout_tasks and "evidence_logistics" not in llm.scout_tasks
    assert "evidence_atmosphere" in llm.scout_tasks


def test_a_confirmed_tag_is_never_downgraded_by_a_website(planned):
    result = go(FakeLLM(parsed(dietary_needs=["vegetarian"])))
    veg = next(p for p in result["recommendations"] if p["name"] == "Open Veg Kitchen")
    assert veg["diet"]["overall"] == "confirmed"


def test_no_websites_means_no_evidence_stage(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, NEAR)
    llm = FakeLLM(parsed(dietary_needs=["vegetarian"]))
    assert "evidence" not in {s["scout"] for s in go(llm)["scouts"]}


def test_the_writer_gets_the_site_description_but_it_is_not_printed_raw(planned, site):
    site("veg.example", "<html><head><meta name='description' content='A neighborhood Thai kitchen serving "
         "noodles and curries since 1998.'></head><body><p>Welcome</p></body></html>")
    seen = {}

    class Spy(FakeLLM):
        async def write(self, brief, shortlist, group):
            seen.update({p["name"]: p["about"] for p in shortlist})
            return await super().write(brief, shortlist, group)

    result = go(Spy(parsed(dietary_needs=[], party_size=2)))
    assert seen["Open Veg Kitchen"].startswith("A neighborhood Thai kitchen")      # the writer decides if it is relevant
    assert "Their website says" not in result["response"]
    assert not any("Read the websites" in n for n in result["notes"])


def test_description_is_cut_at_a_word_boundary():
    html = "<meta property='og:description' content='" + "tasty " * 80 + "'>"
    d = se.page_description(html)
    assert d.endswith("\u2026") and len(d) <= 222 and not d.endswith("tast\u2026")


def test_a_broken_website_does_not_break_the_plan(planned, tmp_path):
    for f in (tmp_path / "pages").iterdir():
        f.unlink()
    result = go(FakeLLM(parsed(dietary_needs=["vegetarian"])))
    assert result["status"] == "ok" and "Early Closer" not in names(result)


def test_snippets_never_start_or_end_mid_word_and_reviews_are_skipped():
    filler = "Hours Press Gift Cards Catering " * 6
    text = filler + "Large Parties and Private Events welcome here. " + filler
    quote = se.find_evidence(text, CFG)["groups"][0]
    assert quote in " ".join(text.split()) and quote[0].isalpha() and not quote.startswith(("ours", "ress"))
    review = "Amazing dinner, great outdoor seating and a European feel. Read more"
    assert "outdoor" not in se.find_evidence(review, CFG)


def test_a_party_of_six_phone_note_is_not_group_dining():
    assert "groups" not in se.find_evidence("We do not need your phone number, unless you are a party of 6 or more.", CFG)


def test_the_answer_says_how_many_websites_were_read(planned):
    result = go(FakeLLM(parsed(dietary_needs=["vegetarian"])))
    assert any(n.startswith("Read the websites of") for n in result["notes"]), result["notes"]


def test_a_site_that_failed_is_not_retried_within_the_hour(site, tmp_path):
    first = se.scan_site("https://flaky.example/", CFG)
    assert first["error"]
    site("flaky.example", "<p>Vegan options</p>")                 # the site comes back, but the failure is remembered
    assert se.scan_site("https://flaky.example/", CFG)["error"]
    cache = se._cache_file("https://flaky.example/")
    import json as _json, time as _time
    saved = _json.loads(cache.read_text())
    saved["at"] = _time.time() - (CFG["fetch"]["error_cache_ttl_hours"] * 3600 + 5)
    cache.write_text(_json.dumps(saved))
    assert se.scan_site("https://flaky.example/", CFG)["evidence"].get("vegan")   # after the hour it tries again


# ------------------------------------------------------------------ quotes must be about the place

def test_a_quote_is_the_whole_sentence_not_a_window_cut_mid_thought():
    text = "Welcome to Casa. Our cozy dining room seats forty and glows with candlelight every evening. Reserve online."
    assert se.find_evidence(text, CFG)["cozy"] == ["Our cozy dining room seats forty and glows with candlelight every evening."]


def test_vibe_adjectives_in_marketing_copy_are_not_evidence():
    copy = ("Every meal you enjoy strengthens small businesses and builds a vibrant neighborhood. "
            "Robert is an American contemporary abstract painter whose large, strong and vibrant brushstrokes fill the walls of the gallery.")
    assert "lively" not in se.find_evidence(copy, CFG)


def test_a_vibe_adjective_counts_when_the_sentence_is_about_the_room():
    found = se.find_evidence("Come for the lively atmosphere and stay for the paella and sangria.", CFG)
    assert found["lively"] == ["Come for the lively atmosphere and stay for the paella and sangria."]


def test_a_bare_dj_or_jazz_word_is_not_live_music():
    assert "live_music" not in se.find_evidence("Our chef trained under a famous DJ-turned-restaurateur and loves jazz-age cocktails history.", CFG)
    assert "live_music" in se.find_evidence("Join us Fridays for live jazz in the back room.", CFG)


def test_run_on_navigation_text_falls_back_to_a_short_window_for_diet_topics():
    nav = "Home About Menu Gallery Vegan Options Catering Contact Reservations Gift Cards Careers Press Events Order Online"
    assert se.find_evidence(nav, CFG)["vegan"][0] in " ".join(nav.split())


def test_a_vibe_sentence_about_the_neighbourhood_an_artist_or_a_cause_is_not_evidence():
    for text in ("Our lively atmosphere supports the whole neighborhood and local businesses.",
                 "The dining room shows a vibrant gallery of paintings by local artists.",
                 "Our cozy room is open late"):                     # a fragment with no full stop is not a quotable sentence
        assert "lively" not in se.find_evidence(text, CFG) and "cozy" not in se.find_evidence(text, CFG), text


def test_cached_evidence_is_not_reused_after_the_evidence_rules_change(site, monkeypatch):
    site("rules.example", "<p>Our dining room has a lively atmosphere every night of the week.</p>")
    assert "lively" in se.scan_site("https://rules.example/", CFG)["evidence"]
    stricter = {**CFG, "off_topic_words": CFG["off_topic_words"] + ["week"]}          # same page, new rule
    assert "lively" not in se.scan_site("https://rules.example/", stricter)["evidence"]


def test_a_menu_price_dump_is_not_evidence():
    cfg = se.config()
    dump = "$16 Chicken $17 Pulled Pork $17 Grilled Shrimp $18 Sliced Steak $18 Chopped Veggies with your choice of veggie or beef chili."
    assert se.find_evidence(dump, cfg).get("vegetarian") is None
    one = "Every burger comes with a vegetarian patty option for $2 more, made fresh each morning."
    assert se.find_evidence(one, cfg).get("vegetarian")


# ------------------------------------------------------------------ a slow or broken website never breaks a plan

class _Raw:
    def __init__(self, exc):
        self.exc = exc

    def read(self, *a, **k):
        raise self.exc


class _Resp:
    def __init__(self, exc):
        self.raw, self.status_code, self.is_redirect = _Raw(exc), 200, False
        self.headers, self.encoding = {"content-type": "text/html"}, "utf-8"

    def close(self):
        pass


def _fresh_cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(se, "_is_public", lambda host: True)
    cfg = dict(se.config())
    cfg["fetch"] = {**cfg["fetch"], "run_budget_s": 1}
    return cfg


@pytest.mark.parametrize("name", ["ReadTimeoutError", "ProtocolError", "ConnectionResetError"])
def test_a_body_read_failure_is_a_failed_fetch_not_a_crash(monkeypatch, tmp_path, name):
    import requests
    errors = {"ReadTimeoutError": type("ReadTimeoutError", (Exception,), {}),
              "ProtocolError": type("ProtocolError", (Exception,), {}), "ConnectionResetError": ConnectionResetError}
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp(errors[name]("boom")))
    cfg = _fresh_cfg(tmp_path, monkeypatch)
    with pytest.raises(se.FetchError) as caught:
        se.http_get("http://slow.example/", cfg)
    assert caught.value.args[0] == name


def test_scan_site_turns_any_surprise_into_an_error_result(monkeypatch, tmp_path):
    cfg = _fresh_cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(se, "allowed_by_robots", lambda *a, **k: (_ for _ in ()).throw(ValueError("odd page")))
    result = se.scan_site("http://odd.example/", cfg)
    assert result["error"] == "unreadable (ValueError)" and result["evidence"] == {}


def test_one_slow_site_is_skipped_when_the_time_budget_runs_out(monkeypatch, tmp_path):
    import time
    cfg = _fresh_cfg(tmp_path, monkeypatch)

    def fake_scan(url, cfg):
        if "slow" in url:
            time.sleep(3)
        return {"url": url, "pages": [url], "evidence": {}, "about": "", "error": None}

    monkeypatch.setattr(se, "scan_site", fake_scan)
    started = time.time()
    out = se.scan_many({"a": "http://fast.example/", "b": "http://slow.example/"}, cfg)
    assert time.time() - started < 2.5
    assert out["a"]["error"] is None and out["b"]["error"] == "timed out"


def test_a_failing_website_step_does_not_fail_the_plan(planned, monkeypatch):
    called = []

    def boom(*a, **k):
        called.append(1)
        raise RuntimeError("socket exploded")

    monkeypatch.setattr(se, "scan_many", boom)
    result = go(FakeLLM(parsed(dietary_needs=["vegetarian"], wants_outdoor=True, party_size=8)))
    assert called, "the planner never tried to read websites, so this test proves nothing"
    assert result["status"] == "ok" and any("Could not read restaurant websites" in n for n in result["notes"])


# ------------------------------------------------------------------ searching a site for one dish

def test_a_dish_is_found_on_the_menu_page_ignoring_accents_and_case(site):
    site("sushi.example", "<p>Welcome</p><a href='/menu'>Menu</a>")
    site("sushi.example", "<ul><li>Yellowtail Jalapeño</li><li>Spicy tuna roll</li></ul>", "/menu")
    out = se.search_site("https://sushi.example/", ["yellowtail jalapeno", "uni"], CFG)
    assert out["matches"]["yellowtail jalapeno"][0] == {"quote": "Yellowtail Jalapeño", "url": "https://sushi.example/menu"}
    assert "uni" not in out["matches"] and out["error"] is None          # not found on the pages read


def test_all_words_of_the_dish_must_be_in_the_same_line(site):
    site("one.example", "<p>Fresh yellowtail daily.</p><p>We love a good jalapeno margarita.</p>")
    assert se.search_site("https://one.example/", ["yellowtail jalapeno"], CFG)["matches"] == {}


def test_search_many_reports_a_missing_site_as_an_error_not_a_crash(site):
    site("ok.example", "<p>Yellowtail jalapeno on the omakase.</p>")
    out = se.search_many({"a": "https://ok.example/", "b": "https://gone.example/"}, ["yellowtail jalapeno"], CFG)
    assert out["a"]["matches"] and out["b"]["error"] and out["b"]["matches"] == {}
