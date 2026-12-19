import json
import pytest
from core import config
from core.context import ContextStore
from core.discovery import TRAITS, Discovery, QUESTIONS, interpret_text
from core.domain import DomainRegistry
from core.live_resources import QuotaGuard, YouTubeClient, discover, parse_duration_minutes
from core.llm import ChatProvider, RulesProvider, extract_rules, validate_ratings
from core.pathway import build_pathway

REG = DomainRegistry()
ALL_ROLES = [r.role_id for r in REG.all_roles()]


# ------------------------------------------------------------------ pack integrity (every domain)
@pytest.mark.parametrize("domain_id", sorted(REG.packs))
def test_pack_integrity(domain_id):
    pack = REG.packs[domain_id]
    assert "src_youtube_live" in pack.sources
    for sk in pack.skills.values():
        h = sk.hours_by_level
        assert h[0] == 0 and h == sorted(h) and len(h) == 4, sk.skill_id
        for pre in sk.prerequisites:
            assert pre["skill"] in pack.skills and 1 <= pre["min_level"] <= 3
        assert sk.search_query
        assert pack.resources_for(sk.skill_id), f"{sk.skill_id} has no resources"
    for r in pack.resources:
        assert r.skill_id in pack.skills and r.source_id in pack.sources
    for role in pack.roles.values():
        assert role.traits and set(role.traits) <= set(TRAITS)
        for req in role.requirements:
            assert req["skill_id"] in pack.skills and 1 <= req["target_level"] <= 3
            assert req["importance"] in {"core", "recommended"}
            assert all(f in pack.facts for f in req["fact_ids"])
    # prerequisite graph is acyclic
    seen, stack = set(), set()

    def visit(n):
        assert n not in stack, f"cycle at {n}"
        if n in seen:
            return
        stack.add(n)
        for pre in pack.skills[n].prerequisites:
            visit(pre["skill"])
        stack.discard(n)
        seen.add(n)
    for n in pack.skills:
        visit(n)


NEUTRAL = {"hours_per_week": 10, "timeframe_months": 8, "budget": "none", "internet": "unreliable", "device": "old_laptop"}


@pytest.mark.parametrize("role_id", ALL_ROLES)
def test_every_role_builds_a_pathway(role_id):
    pack = REG.pack_for_role(role_id)
    pw = build_pathway(pack, role_id, NEUTRAL)
    assert pw.steps and all(s.search_links and s.search_links[0]["url"].startswith("https://www.youtube.com/results?search_query=") for s in pw.steps)
    order = [s.skill_id for s in pw.steps]
    for s in pw.steps:
        for pre in pack.skills[s.skill_id].prerequisites:
            if pre["skill"] in order:
                assert order.index(pre["skill"]) < order.index(s.skill_id)


# ------------------------------------------------------------------ role matching
@pytest.mark.parametrize("text,expected", [
    ("I want to be a frontend developer", ["frontend_developer"]),
    ("become a data analyst", ["junior_data_analyst"]),
    ("I want to be a UI/UX designer", ["ux_ui_designer"]),
    ("I want to learn ethical hacking", ["pentester"]),
    ("I want to be a SOC analyst", ["soc_analyst"]),
    ("logo design is my thing", ["graphic_designer"]),
    ("I want to do UI design", ["ux_ui_designer"]),
])
def test_clear_goals_match_one_role(text, expected):
    assert REG.match_roles(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("I want to be a backend developer", {"backend_python", "backend_node"}),
    ("I want to learn programming", {"frontend_developer", "backend_python", "backend_node"}),
    ("something in cybersecurity", {"soc_analyst", "pentester"}),
    ("I want to be a designer", {"ux_ui_designer", "graphic_designer"}),
])
def test_vague_goals_are_ambiguous_not_guessed(text, expected):
    assert set(REG.match_roles(text)) == expected


def test_aliases_match_whole_words_only():
    assert REG.match_roles("I want to build a guide for my team") == []


# ------------------------------------------------------------------ discovery
def run_disc(prefs):
    d = Discovery(REG)
    while (q := d.next_question()):
        d.answer(q["id"], prefs.get(q["id"], 0))
    return d


def test_discovery_finds_designers_hackers_and_web_builders():
    designer = run_disc(dict(afternoon=0, annoying_app=0, problem_type=3, coding_hours=2, headline=1, reward=2, people=0))
    assert designer.recommend()[0]["family"] == "graphic"
    hacker = run_disc(dict(afternoon=4, annoying_app=2, problem_type=0, coding_hours=0, headline=0, reward=3, people=1))
    assert hacker.recommend()[0]["family"] == "pentest"
    web = run_disc(dict(afternoon=3, annoying_app=1, problem_type=0, coding_hours=1, headline=3, reward=0, people=1))
    assert web.recommend()[0]["family"] == "frontend"


def test_discovery_stops_early_when_clear_and_can_continue_on_request():
    d = run_disc(dict(afternoon=4, annoying_app=2, problem_type=0, coding_hours=0, headline=0, reward=3, people=1))
    assert config.DISC_MIN_QUESTIONS <= len(d.asked) < len(QUESTIONS)
    d.keep_going = True
    assert d.next_question() is not None


def test_backend_languages_collapse_into_one_recommendation():
    d = Discovery(REG)
    d.apply(dict(logic=3))
    fams = [r["family"] for r in d.recommend(8)]
    assert fams.count("backend") <= 1
    rec = next(r for r in d.recommend(8) if r["family"] == "backend")
    assert set(rec["roles"]) == {"backend_python", "backend_node"}


def test_free_text_maps_to_traits_and_informal_creative_work_cues():
    t = interpret_text("I love design and making logos, and I enjoy talking to people")
    assert t.get("visual") and t.get("empathy")
    writing = interpret_text("I enjoy copywriting, content writing, and telling stories")
    assert writing.get("empathy")
    creator = interpret_text("I like content creation, video editing, and photography")
    assert creator.get("visual") and creator.get("interactive")
    life = interpret_text("I enjoy event planning, tracking results, and helping customers")
    assert life.get("logic") and life.get("data") and life.get("empathy")
    everyday = interpret_text("I enjoy gardening, cooking and coaching my football team")
    assert everyday.get("logic") and everyday.get("empathy")
    assert interpret_text("hello there") == {}


# ------------------------------------------------------------------ domain specifics
def test_security_roles_carry_an_ethics_advisory():
    for rid in ("soc_analyst", "pentester"):
        pw = build_pathway(REG.pack_for_role(rid), rid, NEUTRAL)
        assert "permission" in pw.advisory
    assert build_pathway(REG.pack_for_role("frontend_developer"), "frontend_developer", NEUTRAL).advisory == ""


def test_phone_only_is_honest_about_coding_domains():
    pw = build_pathway(REG.pack_for_role("frontend_developer"), "frontend_developer", {**NEUTRAL, "device": "phone_only"})
    assert any(s.resource is None for s in pw.steps) and pw.risk_level == 3


def test_phone_only_can_still_start_graphic_design():
    pw = build_pathway(REG.pack_for_role("graphic_designer"), "graphic_designer", {**NEUTRAL, "device": "phone_only"})
    tools = next(s for s in pw.steps if s.skill_id == "design_tool_basics")
    assert tools.resource is not None and tools.resource["provider"] == "Canva"


def test_paid_option_is_excluded_for_free_only_learners():
    pw = build_pathway(REG.pack_for_role("soc_analyst"), "soc_analyst", NEUTRAL)
    siem = next(s for s in pw.steps if s.skill_id == "log_analysis_siem")
    assert all(a["resource_id"] != "res_thm_soc" for a in siem.alternatives)
    assert any(e["resource_id"] == "res_thm_soc" for e in siem.excluded)


def test_switching_goal_keeps_constraints_and_drops_foreign_skills():
    st = ContextStore()
    st.answer("budget", "none")
    st.answer("skill:spreadsheets_basic", 1)
    st.answer("skill:python_basics", 1)
    st.set_goal("frontend_developer", "x", REG.packs["web_frontend"])
    assert "budget" in st.items and "skill:spreadsheets_basic" not in st.items and "skill:python_basics" not in st.items


def test_extraction_uses_word_boundaries_and_new_skills():
    assert not any(u.dimension == "skill:git_basics" for u in extract_rules("I like digital art"))
    got = {u.dimension: u.value for u in extract_rules("I know a little HTML and CSS, and I have used Git")}
    assert got["skill:html_css"] == 1 and got["skill:git_basics"] == 1


# ------------------------------------------------------------------ live resources
def fake_fetch_factory(calls):
    def fake(url):
        calls.append(url)
        if "/search" in url:
            return {"items": [{"id": {"videoId": "vid1"}}, {"id": {"videoId": "vid2"}}, {"id": {"videoId": "vid3"}}, {"id": {"videoId": "vid4"}}]}
        return {"items": [
            {"id": "vid1", "snippet": {"title": "HTML and CSS tutorial for beginners", "channelTitle": "Chan", "publishedAt": "2025-06-01T00:00:00Z"},
             "contentDetails": {"duration": "PT14M5S"}, "statistics": {"viewCount": "250000"}},
            {"id": "vid2", "snippet": {"title": "Random reaction compilation", "channelTitle": "X", "publishedAt": "2019-01-01T00:00:00Z"},
             "contentDetails": {"duration": "PT9M"}, "statistics": {"viewCount": "10"}},
            {"id": "vid3", "snippet": {"title": "Too short", "channelTitle": "X", "publishedAt": "2025-01-01T00:00:00Z"},
             "contentDetails": {"duration": "PT4M59S"}, "statistics": {"viewCount": "100"}},
            {"id": "vid4", "snippet": {"title": "Too long", "channelTitle": "X", "publishedAt": "2025-01-01T00:00:00Z"},
             "contentDetails": {"duration": "PT15M1S"}, "statistics": {"viewCount": "100"}}]}
    return fake


def test_youtube_api_results_are_exactly_filtered_to_five_through_fifteen_minutes(tmp_path):
    client = YouTubeClient("KEY", fetch=fake_fetch_factory([]), cache_path=tmp_path / "duration.json")
    videos = client.search_videos("HTML CSS tutorial")
    assert {video["id"] for video in videos} == {"vid1", "vid2"}
    assert all(5 <= video["minutes"] <= 15 for video in videos)


def test_duration_parsing():
    assert parse_duration_minutes("PT12M30S") == 12.5 and parse_duration_minutes("PT1H2M") == 62 and parse_duration_minutes("garbage") is None


def test_live_discovery_returns_real_ids_filters_junk_and_caches(tmp_path):
    calls = []
    client = YouTubeClient("KEY", fetch=fake_fetch_factory(calls), cache_path=tmp_path / "c.json")
    pack = REG.packs["web_frontend"]
    extras, notes = discover(client, RulesProvider(), pack, ["html_css"], {"session_length_pref": "short"})
    got = extras["html_css"]
    assert [r.resource_id for r in got] == ["yt_vid1"]                      # junk video filtered by relevance
    assert got[0].url == "https://www.youtube.com/watch?v=vid1" and got[0].origin == "live" and got[0].published == "2025-06-01"
    assert not got[0].verified and not notes
    n = len(calls)
    discover(client, RulesProvider(), pack, ["html_css"], {"session_length_pref": "short"})
    assert len(calls) == n                                                    # served from cache


def test_live_candidates_enter_the_same_pipeline_as_curated_ones(tmp_path):
    client = YouTubeClient("KEY", fetch=fake_fetch_factory([]), cache_path=tmp_path / "c.json")
    pack = REG.packs["web_frontend"]
    extras, _ = discover(client, RulesProvider(), pack, ["html_css"], {})
    pw = build_pathway(pack, "frontend_developer", {**NEUTRAL, "session_length_pref": "short", "format_pref": "short_video"}, extras=extras)
    step = pw.steps[0]
    shown = [step.resource] + step.alternatives
    assert any(r["resource_id"] == "yt_vid1" and r["origin"] == "live" for r in shown if r)
    assert step.resource["origin"] in {"curated", "live"}


def test_llm_cannot_invent_resources():
    cands = [{"id": "vid1", "title": "x"}]
    out = validate_ratings([{"id": "vid1", "relevance": 0.9, "reason": "good"}, {"id": "made_up", "relevance": 1.0}], cands)
    assert set(out) == {"vid1"}


def test_quota_guard_and_errors_never_crash(tmp_path):
    pack = REG.packs["web_frontend"]
    tiny = YouTubeClient("KEY", fetch=fake_fetch_factory([]), cache_path=tmp_path / "a.json", max_units=50)
    extras, notes = discover(tiny, RulesProvider(), pack, ["html_css", "js_basics"], {})
    assert extras == {} and any("quota" in n.lower() for n in notes)

    def boom(url):
        raise OSError("network down")
    broken = YouTubeClient("KEY", fetch=boom, cache_path=tmp_path / "b.json")
    extras, notes = discover(broken, RulesProvider(), pack, ["html_css"], {})
    assert extras == {} and any("unavailable" in n for n in notes)


# ------------------------------------------------------------------ conversational layer
def test_phrase_falls_back_to_the_original_question(monkeypatch, tmp_path):
    from core.llm_router import LLMRouter
    q = "How many hours can you study?"
    assert RulesProvider().phrase(q) == q

    def boom(url, headers, payload, timeout):
        raise OSError("api down")
    router = LLMRouter(keys={"groq": "k"}, models={"groq": "m"}, transport=boom, usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")
    monkeypatch.setattr(config, "LLM_PHRASE", True)
    p = ChatProvider(router)
    assert p.phrase(q) == q and p.interpret_interests("I love design and I enjoy making posters for my friends")["visual"]
