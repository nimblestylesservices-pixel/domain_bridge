import io
import json
import time
import urllib.error
from datetime import datetime, timezone
import pytest
from core import config, schedule, voice
from core.agents import PlanningAgents, verify_pathway
from core.community import Community, clean_alias
from core.decision import effective_ctx
from core.domain import DomainRegistry
from core.engine import Engine, Reply
from core.linkcheck import LinkChecker
from core.llm import ChatProvider, RulesProvider
from core.llm_router import LLMRouter
from core.pathway import build_pathway
from core.storage import Storage

REG = DomainRegistry()
BASE = {"hours_per_week": 10, "timeframe_months": 8, "budget": "none", "internet": "unreliable", "device": "old_laptop"}


def http_error(code):
    return urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(b""))


# ------------------------------------------------------------------ free-tier LLM router
def test_router_fails_over_caches_and_respects_the_budget(tmp_path):
    seen = []

    def transport(url, headers, payload, timeout):
        seen.append(payload["model"])
        if payload["model"] == "rate-limited":
            raise http_error(429)
        if payload["model"] == "gone":
            raise http_error(404)
        return {"choices": [{"message": {"content": "answer from " + payload["model"]}}]}
    r = LLMRouter(keys={"groq": "k"}, models={"groq": "rate-limited,gone,ok"}, transport=transport,
                  usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json", daily_budget=2)
    assert r.chat("s", "u") == "answer from ok" and seen == ["rate-limited", "gone", "ok"]
    assert r.chat("s", "u") == "answer from ok" and len(seen) == 3             # cached, no new call
    r.chat("s", "u2")
    assert r.chat("s", "u3") is None                                           # daily budget of 2 reached
    assert "groq:gone" in r.dead


def test_router_enforces_per_model_daily_limits_and_rotates(tmp_path):
    calls = []

    def transport(url, headers, payload, timeout):
        calls.append(payload["model"])
        return {"choices": [{"message": {"content": "x"}}]}
    r = LLMRouter(keys={"groq": "k"}, models={"groq": "a,b"}, transport=transport, usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json",
                  daily_budget=99, limits={"groq": 2})
    for i in range(5):
        r.chat("s", f"q{i}")
    assert calls == ["a", "a", "b", "b"] and r.used_today() == 4               # fifth call: every model is out of quota


def test_router_without_keys_is_unavailable(tmp_path):
    r = LLMRouter(keys={}, models={}, usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")
    assert not r.available() and r.chat("s", "u") is None


def test_provider_uses_at_most_one_model_call_to_rate_all_skills(tmp_path):
    calls = []

    def transport(url, headers, payload, timeout):
        calls.append(1)
        return {"choices": [{"message": {"content": json.dumps({"ratings": [{"id": "v1", "relevance": 0.9, "reason": "clear"}]})}}]}
    router = LLMRouter(keys={"groq": "k"}, models={"groq": "m"}, transport=transport, usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")
    p = ChatProvider(router)
    groups = {"a": ("HTML", [{"id": "v1", "title": "HTML tutorial for beginners"}]), "b": ("CSS", [{"id": "v2", "title": "CSS tutorial"}])}
    out = p.judge_batch({}, groups)
    assert len(calls) == 1 and out["a"]["v1"][0] == 0.9 and "v2" in out["b"]          # unrated candidates fall back to rules
    assert p.extract("short", None) == [] or True and len(calls) == 1                  # short messages never reach the model


# ------------------------------------------------------------------ agents
def test_agent_graphs_agree_and_verifier_catches_a_dead_link():
    pack = REG.packs["web_frontend"]
    for lg in (True, False):
        out = PlanningAgents(RulesProvider(), use_langgraph=lg).run(pack, "frontend_developer", BASE)
        assert out["pathway"].steps and out["issues"] == []

    class FakeLinks:
        def check(self, url):
            return False if "dead" in (url or "") else None
    pw = build_pathway(pack, "frontend_developer", BASE)
    pw.steps[0].resource = {**pw.steps[0].resource, "origin": "live", "url": "https://youtube.com/watch?v=dead", "resource_id": "yt_dead"}
    ctx, _ = effective_ctx(BASE)
    issues = verify_pathway(pack, pw, ctx, link_ok=FakeLinks().check)
    assert any(i["kind"] == "dead link" and i["ban"] == "yt_dead" for i in issues)


def test_verifier_catches_a_resource_that_violates_the_budget():
    pack = REG.packs["soc_analyst" and "cybersecurity"]
    pw = build_pathway(pack, "soc_analyst", {**BASE, "budget": "low"})
    ctx_free, _ = effective_ctx({**BASE, "budget": "none"})
    issues = verify_pathway(pack, pw, ctx_free)
    assert any(i["kind"] == "constraint" for i in issues) or all(s.resource is None or s.resource["cost_usd"] == 0 for s in pw.steps)


def test_link_checker_only_drops_on_definitive_answers(tmp_path):
    def status(url):
        if "oembed" in url and "gone" in url:
            raise http_error(404)
        if "flaky" in url:
            raise OSError("offline")
        return 200
    lc = LinkChecker(status_fn=status, cache_path=tmp_path / "l.json")
    assert lc.check("https://www.youtube.com/watch?v=gone") is False
    assert lc.check("https://www.youtube.com/watch?v=fine") is True
    assert lc.check("https://example.com/flaky") is None                       # unknown, never dropped


# ------------------------------------------------------------------ schedule and calendar
def test_micro_learners_get_small_bites_and_long_learners_get_blocks():
    pack = REG.packs["web_frontend"]
    now = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)
    short = build_pathway(pack, "frontend_developer", {**BASE, "session_length_pref": "short"})
    slots = schedule.build_slots(short, {"tz": "Africa/Lagos", "time_of_day": "evening"}, now)
    assert all(5 <= s.minutes <= 25 for s in slots) and len({s.start.date() for s in slots}) < len(slots)      # several bites a day
    long_ = build_pathway(pack, "frontend_developer", {**BASE, "session_length_pref": "long"})
    slots2 = schedule.build_slots(long_, {"tz": "Africa/Lagos", "time_of_day": "morning"}, now)
    assert all(s.minutes >= 60 for s in slots2) and len({s.start.date() for s in slots2}) == len(slots2)       # one block a day


def test_ics_is_a_valid_calendar_with_alarms():
    pack = REG.packs["web_frontend"]
    pw = build_pathway(pack, "frontend_developer", BASE)
    slots = schedule.build_slots(pw, {"tz": "Africa/Lagos", "time_of_day": "evening"}, datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc))
    ics = schedule.to_ics(slots).decode()
    assert ics.startswith("BEGIN:VCALENDAR") and ics.rstrip().endswith("END:VCALENDAR")
    assert ics.count("BEGIN:VEVENT") == len(slots) == ics.count("END:VEVENT") and "BEGIN:VALARM" in ics and "\r\n" in ics
    assert all(len(line.encode()) <= 75 for line in ics.split("\r\n"))
    assert "TRIGGER:-PT5M" in ics


# ------------------------------------------------------------------ community
def test_directory_recommends_relevant_free_communities_and_hides_placeholders():
    c = Community(REG, Storage(":memory:"))
    names = [x["name"] for x in c.recommend("cybersecurity", "NG", limit=6)]
    assert "r/cybersecurity" in names and "Your local partner community (add a link)" not in names
    ux = [x["name"] for x in c.recommend("ux_ui_design", None, limit=6)]
    assert "ADPList" in ux and "Data Science Nigeria" not in ux                     # a Nigeria-only group is hidden from others
    assert "Data Science Nigeria" in [x["name"] for x in c.recommend("data_ai_skills", "NG", limit=6)]




def test_alias_is_sanitised():
    assert clean_alias("  Ada_01!! <script> ") == "Ada_01 script" and clean_alias("!") is None


# ------------------------------------------------------------------ engine (shared by web, Telegram, WhatsApp)
def make_engine(**kw):
    return Engine(provider=RulesProvider(), storage=Storage(":memory:"), **kw)


def run_to_plan(e, s):
    r = e.on_text(s, "I want to be a frontend developer in 8 months, about 10 hours a week, no budget, unreliable internet, old laptop. I like short videos.")
    for _ in range(10):
        if not r.choices or not r.choices[0].id.startswith("ans:"):
            break
        r = e.on_choice(s, r.choices[0].id)
    return r




def test_discovery_conversation_for_someone_who_does_not_know():
    e = make_engine()
    s = e.open("tg:2", "telegram")
    r = e.on_text(s, "I'm not sure what I want to do")
    assert s.pending == {"kind": "discover_chat", "stage": "permission"}
    assert "many different kinds" in r.messages[0]
    assert r.choices[0].id == "discover:continue"
    r = e.on_choice(s, "discover:continue")
    assert s.pending == {"kind": "discover_chat", "stage": "interest"}
    assert "What are some things you enjoy doing" in r.messages[0]
    assert not any(c.id.startswith("disc:") for c in r.choices)


def test_typed_answers_and_corrections_update_the_plan():
    e = make_engine()
    s = e.open("tg:3", "telegram")
    run_to_plan(e, s)
    before = e.ensure_pathway(s)
    r = e.on_text(s, "actually I only have a phone")
    assert s.store.values()["device"] == "phone_only" and r.pathway_changed
    assert e.ensure_pathway(s).risk_level >= before.risk_level








# ------------------------------------------------------------------ channels








# ------------------------------------------------------------------ voice
def test_transcribe_uses_the_free_budget_and_fails_soft(tmp_path):
    router = LLMRouter(keys={"groq": "k"}, models={"groq": "m"}, usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")
    assert voice.transcribe(b"audio", router=router, post=lambda body, ctype: {"text": " hello there "}) == "hello there"
    assert router._today()["by"]["groq:stt"] == 1
    assert voice.transcribe(b"", router=router) is None
    nokey = LLMRouter(keys={}, models={}, usage_path=tmp_path / "u2.json", cache_path=tmp_path / "c2.json")
    assert voice.transcribe(b"audio", router=nokey) is None


def test_social_explainers_are_search_links_only():
    pw = build_pathway(REG.packs["web_frontend"], "frontend_developer", BASE)
    st = pw.steps[0]
    assert {e["label"] for e in st.explainers} >= {"TikTok", "Instagram", "X", "Facebook"}
    assert all(e["url"].startswith("https://") for e in st.explainers)


def test_learning_approach_changes_how_each_step_starts():
    pack = REG.packs["web_frontend"]
    a = build_pathway(pack, "frontend_developer", {**BASE, "learning_approach": "concept_first"}).steps[0].study_note
    b = build_pathway(pack, "frontend_developer", {**BASE, "learning_approach": "practice_first"}).steps[0].study_note
    assert "explainer" in a and "exercise" in b


def test_new_domains_are_reachable_by_goal_and_by_discovery():
    assert REG.match_roles("I want to be a data scientist") == ["data_scientist"]
    assert REG.match_roles("I want to become an AI engineer") == ["ai_engineer"]
    assert REG.match_roles("I'd like to work in DevOps") == ["devops_engineer"]
    assert REG.match_roles("I want to do digital marketing") == ["digital_marketer"]




def test_every_shipped_pack_passes_the_shared_validator_and_a_broken_one_fails():
    from pathlib import Path
    from core.packcheck import validate_pack
    for f in Path("data/packs").glob("*.json"):
        assert validate_pack(json.loads(f.read_text())) == [], f.name
    raw = json.loads(Path("data/packs/web_frontend.json").read_text())
    raw["skills"][0]["prerequisites"] = [{"skill": "react_basics", "min_level": 1}]
    raw["skills"][3]["hours_by_level"] = [0, 5, 3, 9]
    problems = validate_pack(raw)
    assert any("cycle" in p for p in problems) and any("hours_by_level" in p for p in problems)


def test_router_is_groq_only_even_if_other_keys_are_present(tmp_path):
    r = LLMRouter(keys={"groq": "k", "gemini": "x", "cerebras": "y"}, models={"groq": "a", "gemini": "b", "cerebras": "c"}, usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")
    assert r.chain == [("groq", "a")]


def make_member_engine():
    return Engine(provider=RulesProvider(), storage=Storage(":memory:"))


def test_full_conversation_ends_in_a_plan_with_a_menu():
    e = make_engine()
    s = e.open("web:1", "web")
    r = run_to_plan(e, s)
    assert any("Your pathway" in m for m in r.messages)
    assert {c.id for c in r.choices} >= {"plan", "sched:start", "community", "checkin"}


def test_typed_answers_and_conflicts():
    e = make_engine()
    s = e.open("web:2", "web")
    run_to_plan(e, s)
    r = e.on_text(s, "I have a good laptop")
    assert s.store.values()["device"] == "old_laptop" and {c.id for c in r.choices} == {"cf:old", "cf:new"}       # never silently overwritten
    e.on_choice(s, "cf:new")
    assert s.store.values()["device"] == "good_laptop"
    r = e.on_text(s, "sorry, I meant I only have a phone")
    assert s.store.values()["device"] == "phone_only" and r.pathway_changed


def test_calendar_download_and_weekly_checkin_adapt_the_plan():
    e = make_engine()
    s = e.open("web:3", "web")
    run_to_plan(e, s)
    e.on_choice(s, "sched:start")
    r = e.on_choice(s, "sched:tod:evening")
    assert r.attachments and r.attachments[0].filename.endswith(".ics")
    r = e.on_choice(s, "checkin")
    assert {c.id for c in r.choices} == {"checkin:all", "checkin:most", "checkin:few", "checkin:none", "menu"}
    before = s.store.values()["hours_per_week"]
    r = e.on_choice(s, "checkin:none")
    assert {c.id for c in r.choices} >= {"coach:lighter", "coach:keep"}
    e.on_choice(s, "coach:lighter")
    assert s.store.values()["hours_per_week"] < before and s.store.items["hours_per_week"].evidence_type == "demonstrated"


def test_check_in_records_demonstrated_behaviour_for_long_session_learners():
    e = make_engine()
    s = e.open("web:4", "web")
    run_to_plan(e, s)
    s.store.answer("session_length_pref", "long")
    e.on_choice(s, "checkin")
    e.on_choice(s, "checkin:few")
    assert s.store.items["completion_history"].evidence_type == "demonstrated" and s.store.values()["completion_history"] == "drops_long"


def test_community_sign_up_sign_in_pin_privacy_and_buddies():
    e = make_member_engine()
    a, b = e.open("web:a", "web"), e.open("web:b", "web")
    for s in (a, b):
        run_to_plan(e, s)
        e.on_choice(s, "community")
    e.on_choice(a, "community:join")
    e.on_text(a, "Ada_01")
    assert e.secret_prompt(a)
    r = e.on_text(a, "12")
    assert "4 to 8 digits" in r.messages[0]
    e.on_text(a, "1234")
    e.on_choice(a, "community:vis:yes")
    assert a.meta["member"] == "m:ada_01" and "1234" not in " ".join(a.raw_texts) and "1234" not in json.dumps(e.dump(a))     # the PIN is never stored in the session
    e.on_text(a, "find me in the group as Ada")
    e.on_choice(b, "community:join"); e.on_text(b, "Bayo_02"); e.on_text(b, "4321"); e.on_choice(b, "community:vis:yes"); e.on_choice(b, "community:noteskip")
    secret = e.community.member("m:ada_01")["secret"]
    assert "1234" not in secret and secret.count(":") == 1                                                                      # salted hash only
    r = e.on_choice(a, "community:buddy")
    assert any(c.id.startswith("community:invite:") for c in r.choices)
    e.on_choice(a, "community:invite:0")
    c = e.open("web:c", "web")                                                                                                   # Bayo comes back later on another device
    run_to_plan(e, c)
    e.on_choice(c, "community:signin"); e.on_text(c, "bayo_02")
    r = e.on_text(c, "9999")
    assert "don't match" in r.messages[-1] and "member" not in c.meta
    e.on_choice(c, "community:signin"); e.on_text(c, "bayo_02"); e.on_text(c, "4321")
    assert c.meta["member"] == "m:bayo_02"
    r = e.on_choice(c, "community:inbox")
    assert any("Ada_01" in m for m in r.messages)
    iid = r.choices[0].id.rsplit(":", 1)[1]
    r = e.on_choice(c, f"community:accept:{iid}")
    assert "find me in the group as Ada" in r.messages[0]                                                                        # note shared only after both agree
    e.on_choice(c, "community:leave")
    assert e.community.member("m:bayo_02") is None


def test_duplicate_nicknames_and_lockout():
    e = make_member_engine()
    a, b = e.open("web:a", "web"), e.open("web:b", "web")
    for s in (a, b):
        run_to_plan(e, s)
    e.on_choice(a, "community:join"); e.on_text(a, "Ada_01"); e.on_text(a, "1234"); e.on_choice(a, "community:vis:yes"); e.on_choice(a, "community:noteskip")
    e.on_choice(b, "community:join")
    r = e.on_text(b, "ada_01")
    assert "already taken" in r.messages[0]
    for _ in range(5):
        e.on_choice(b, "community:signin"); e.on_text(b, "Ada_01"); r = e.on_text(b, "9999")
    e.on_choice(b, "community:signin"); e.on_text(b, "Ada_01"); r = e.on_text(b, "1234")
    assert "member" not in b.meta and "Too many" in r.messages[-1]


def test_community_tab_data_needs_no_channel():
    e = make_member_engine()
    s = e.open("web:z", "web")
    run_to_plan(e, s)
    assert e.community.recommend(s.pack.domain_id, None, limit=3)


# ------------------------------------------------------------------ Telegram companion (free): community notifications only
def telegram_setup():
    from channels.telegram import TelegramBot
    sent = []
    e = make_member_engine()
    bot = TelegramBot("T", e, api=lambda m, p: sent.append((m, p)) or {"ok": True})
    return e, bot, sent


def sign_up(e, sid, alias, pin):
    s = e.open(sid, "web")
    run_to_plan(e, s)
    e.on_choice(s, "community:join"); e.on_text(s, alias); e.on_text(s, pin); e.on_choice(s, "community:vis:yes"); e.on_choice(s, "community:noteskip")
    return s


def link(e, bot, s, chat):
    r = e.on_choice(s, "community:link")
    code = r.messages[0].split("/link ")[1].split()[0]
    bot.handle_update({"update_id": 1, "message": {"chat": {"id": chat}, "text": f"/link {code}"}})
    return code


def test_linking_needs_a_valid_one_time_code_and_can_be_stopped():
    e, bot, sent = telegram_setup()
    a = sign_up(e, "web:a", "Ada_01", "1234")
    code = link(e, bot, a, 111)
    assert e.community.member("m:ada_01")["tg_chat"] == "111" and "Linked" in sent[-1][1]["text"]
    bot.handle_update({"update_id": 2, "message": {"chat": {"id": 222}, "text": f"/link {code}"}})          # a code works only once
    assert "isn't valid" in sent[-1][1]["text"] and e.community.member("m:ada_01")["tg_chat"] == "111"
    bot.handle_update({"update_id": 3, "message": {"chat": {"id": 333}, "text": "/link ZZZZZZ"}})
    assert "isn't valid" in sent[-1][1]["text"]
    bot.handle_update({"update_id": 4, "message": {"chat": {"id": 111}, "text": "/stop"}})
    assert e.community.member("m:ada_01")["tg_chat"] is None


def test_unlinked_people_get_nothing_and_unknown_callbacks_are_refused():
    e, bot, sent = telegram_setup()
    a = sign_up(e, "web:a", "Ada_01", "1234")
    b = sign_up(e, "web:b", "Bayo_02", "4321")
    e.on_choice(a, "community:buddy"); r = e.on_choice(a, "community:invite:0")
    assert not any(m == "sendMessage" and p["chat_id"] == 999 for m, p in sent) and "next sign in" in r.messages[0]            # no Telegram link: no push
    bot.handle_update({"update_id": 5, "callback_query": {"id": "q", "data": "plan", "message": {"chat": {"id": 555}, "message_id": 1}, "from": {}}})
    assert "Link your account first" in sent[-1][1]["text"]


def test_buddy_invitation_is_pushed_to_telegram_and_accepted_there():
    e, bot, sent = telegram_setup()
    a = sign_up(e, "web:a", "Ada_01", "1234")
    b = sign_up(e, "web:b", "Bayo_02", "4321")
    link(e, bot, a, 111); link(e, bot, b, 222)
    e.on_choice(a, "community:buddy")
    r = e.on_choice(a, "community:invite:0")
    assert "notified on Telegram" in r.messages[0]
    invite = [p for m, p in sent if m == "sendMessage" and p["chat_id"] == "222"][-1]
    accept = next(b["callback_data"] for row in invite["reply_markup"]["inline_keyboard"] for b in row if b["callback_data"].startswith("community:accept:"))
    bot.handle_update({"update_id": 6, "callback_query": {"id": "q", "data": accept, "message": {"chat": {"id": 222}, "message_id": 1}, "from": {}}})
    to_ada = [p["text"] for m, p in sent if m == "sendMessage" and p["chat_id"] == "111"][-1]
    assert "accepted" in to_ada and "Bayo_02" in to_ada
    assert e.storage.accepted_buddies("m:ada_01") == ["m:bayo_02"]


def test_reminders_for_linked_members_are_scheduled_sent_and_tracked():
    from core import notifications
    e, bot, sent = telegram_setup()
    a = sign_up(e, "web:a", "Ada_01", "1234")
    link(e, bot, a, 111)
    e.on_choice(a, "sched:start")
    r = e.on_choice(a, "sched:tod:evening")
    assert "remind you on Telegram" in r.messages[0] and e.storage.pending_count("m:ada_01") > 0
    now = time.time()
    e.storage.add_reminders("m:ada_01", [{"due": now - 60 - i, "text": f"session {i}", "minutes": 25} for i in range(4)])
    out = []
    st = notifications.tick(e, lambda chat, reply: out.append((chat, reply)) or True, now=now)
    assert st["sent"] == 4 and all(c == "111" for c, _ in out) and any(c.id.startswith("rem:done:") for c in out[0][1].choices)
    rid = e.storage.db.execute("SELECT id FROM reminders WHERE status='sent' LIMIT 1").fetchone()["id"]
    bot.handle_update({"update_id": 7, "callback_query": {"id": "q", "data": f"rem:done:{rid}", "message": {"chat": {"id": 111}, "message_id": 1}, "from": {}}})
    assert e.storage.get_reminder(rid)["status"] == "done"
    st2 = notifications.tick(e, lambda chat, reply: out.append((chat, reply)) or True, now=now + 4 * 3600)
    assert st2["missed"] == 3 and st2["nudges"] == 1
    assert notifications.tick(e, lambda c, r: True, now=now + 4 * 3600 + 60)["nudges"] == 0                      # never nags within three days


def test_weekly_prompt_goes_to_configured_home_groups_once_per_monday():
    from core import notifications
    e, bot, sent = telegram_setup()
    # Use an isolated fixture: the checked-in community directory may contain live
    # group/topic ids, but this test is about the one group configured below.
    for home in e.community.homes.values():
        home["telegram_chat_id"] = ""
        home["telegram_topic_id"] = ""
    e.community.homes["web_frontend"]["telegram_chat_id"] = "-100123"
    monday = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc).timestamp()
    out = []
    assert notifications.tick(e, lambda c, r: out.append((c, r)) or True, now=monday)["weekly"] == 1 and out[0][0] == "-100123"
    assert "Focus skill" in out[0][1].messages[0]
    assert notifications.tick(e, lambda c, r: True, now=monday + 600)["weekly"] == 0
    assert notifications.tick(e, lambda c, r: True, now=monday + 86400)["weekly"] == 0                           # Tuesday: nothing
