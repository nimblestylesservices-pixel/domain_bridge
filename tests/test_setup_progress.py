import io
import json
import time
import urllib.error
import pytest
from core import config, diagnostics, groupsetup, voice
from core.domain import DomainRegistry
from core.engine import Engine
from core.llm import RulesProvider
from core.llm_router import LLMRouter
from core.pathway import build_pathway
from core.progress import summarize, text_summary
from core.storage import Storage

REG = DomainRegistry()
BASE = {"hours_per_week": 10, "timeframe_months": 8, "budget": "none", "internet": "unreliable", "device": "old_laptop"}


def http_error(code, message):
    return urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(json.dumps({"error": {"message": message}}).encode()))


def router(tmp_path, transport=None, keys=None):
    return LLMRouter(keys=keys if keys is not None else {"groq": "k"}, models={"groq": "m"}, transport=transport, usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")


# ------------------------------------------------------------------ voice and key errors are explained, not swallowed
def test_voice_errors_are_specific_and_actionable(tmp_path):
    r = router(tmp_path)
    text, err = voice.transcribe_ex(b"audio", router=r, post=lambda b, c: (_ for _ in ()).throw(http_error(403, "model not available for this project")))
    assert text is None and "403" in err and "model not available" in err and "STT_MODEL" in err
    text, err = voice.transcribe_ex(b"audio", router=r, post=lambda b, c: (_ for _ in ()).throw(http_error(401, "Invalid API Key")))
    assert "Invalid API Key" in err and "Re-copy" in err
    assert voice.transcribe_ex(b"audio", router=router(tmp_path, keys={}))[1].startswith("GROQ_API_KEY is not set")
    assert voice.transcribe_ex(b"audio", router=r, post=lambda b, c: {"text": ""})[1].startswith("I couldn't hear")
    assert voice.transcribe_ex(b"audio", router=r, post=lambda b, c: {"text": "hello"}) == ("hello", None)


def test_router_remembers_the_providers_own_message(tmp_path):
    def transport(url, headers, payload, timeout):
        raise http_error(401, "Invalid API Key")
    r = router(tmp_path, transport)
    assert r.chat("s", "u") is None and "Invalid API Key" in r.last_error and "401" in r.last_error


def test_router_fails_over_when_a_reasoning_model_returns_empty_content(tmp_path):
    seen = []

    def transport(url, headers, payload, timeout):
        seen.append((payload["model"], payload["max_tokens"]))
        content = None if payload["model"] == "reasoning-model" else "OK"
        return {"choices": [{"message": {"content": content}}]}

    r = LLMRouter(keys={"groq": "k"}, models={"groq": "reasoning-model,working-model"}, transport=transport,
                  usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")
    assert r.chat("s", "u", max_tokens=128) == "OK"
    assert seen == [("reasoning-model", 128), ("working-model", 128)]
    assert "empty chat response" in r.errors["groq:reasoning-model"]


# ------------------------------------------------------------------ setup check
def test_setup_check_reports_pass_fail_skip_with_fixes(tmp_path):
    ok = router(tmp_path, lambda u, h, p, t: {"choices": [{"message": {"content": "OK"}}]})
    assert diagnostics.check_groq(ok).status == diagnostics.PASS
    bad = router(tmp_path / "x" if False else tmp_path, lambda u, h, p, t: (_ for _ in ()).throw(http_error(401, "Invalid API Key")))
    bad._cache.clear()
    c = diagnostics.check_groq(bad)
    assert c.status == diagnostics.FAIL and "Invalid API Key" in c.detail and c.fix
    assert diagnostics.check_groq(router(tmp_path, keys={})).status == diagnostics.SKIP
    assert diagnostics.check_whisper(ok, post=lambda b, c: {"text": ""}).status == diagnostics.PASS               # silence is accepted: the model is reachable
    assert diagnostics.check_whisper(ok, post=lambda b, c: (_ for _ in ()).throw(http_error(403, "no access"))).status == diagnostics.FAIL


def test_setup_check_for_youtube_and_telegram(tmp_path):
    class YT:
        def search_videos(self, *a, **k):
            return [{"title": "Python for beginners"}]

    class BadYT:
        def search_videos(self, *a, **k):
            raise http_error(403, "YouTube Data API v3 has not been used in project 1 or it is disabled")
    assert diagnostics.check_youtube(YT()).status == diagnostics.PASS
    bad = diagnostics.check_youtube(BadYT())
    assert bad.status == diagnostics.FAIL and "has not been used" in bad.detail and "Enable" in bad.fix.replace("enable", "Enable")

    def api(method, payload=None):
        if method == "getMe":
            return {"ok": True, "result": {"id": 7, "username": "demo_bot"}}
        if method == "getWebhookInfo":
            return {"ok": True, "result": {"url": ""}}
        return {"ok": False, "description": "Bad Request: chat not found"}
    checks = diagnostics.check_telegram(api)
    assert checks[0].status == diagnostics.PASS and "demo_bot" in checks[0].detail
    text = diagnostics.render(checks + [diagnostics.check_data()])
    assert "passed" in text and "Domain packs" in text
    assert diagnostics.check_telegram(lambda m, p=None: {"ok": False, "description": "Unauthorized"})[0].status == diagnostics.FAIL


def test_data_and_agent_checks_pass_on_the_shipped_project():
    assert diagnostics.check_data().status == diagnostics.PASS and diagnostics.check_agents().status in (diagnostics.PASS, diagnostics.WARN)


# ------------------------------------------------------------------ real Telegram group setup
def test_group_setup_finds_groups_checks_admin_and_writes_the_link(tmp_path):
    calls = []

    def api(method, payload=None):
        calls.append(method)
        if method == "getUpdates":
            return {"ok": True, "result": [{"update_id": 1, "my_chat_member": {"chat": {"id": -1001, "type": "supergroup", "title": "DomainBridge Community"}}},
                                           {"update_id": 2, "message": {"chat": {"id": 55, "type": "private"}}}]}
        if method == "getChatMember":
            return {"ok": True, "result": {"status": "administrator"}}
        if method == "createChatInviteLink":
            return {"ok": True, "result": {"invite_link": "https://t.me/+AbCd123"}}
        return {"ok": False}
    groups = groupsetup.find_groups(api)
    assert groups == [{"id": -1001, "title": "DomainBridge Community"}]                       # private chats are ignored
    assert groupsetup.bot_is_admin(api, -1001, 7)[0]
    link, err = groupsetup.make_invite_link(api, -1001)
    assert link == "https://t.me/+AbCd123" and err is None
    path = tmp_path / "community.json"
    path.write_text(json.dumps({"homes": {"all": {"telegram": "", "telegram_chat_id": ""}}, "directory": []}))
    groupsetup.write_home(path, "all", link, -1001)
    home = json.loads(path.read_text())["homes"]["all"]
    assert home["telegram"] == link and home["telegram_chat_id"] == "-1001"
    assert groupsetup.make_invite_link(lambda m, p=None: {"ok": False, "description": "not enough rights"}, 1) == (None, "not enough rights")


def test_members_get_the_real_group_link_and_the_bot_stays_quiet_in_groups(tmp_path):
    from channels.telegram import TelegramBot
    path = tmp_path / "community.json"
    data = json.loads(open(config.COMMUNITY_PATH).read())
    data["homes"]["all"]["telegram"] = "https://t.me/+RealLink"
    path.write_text(json.dumps(data))
    from core.community import Community
    st = Storage(":memory:")
    e = Engine(provider=RulesProvider(), storage=st, community=Community(REG, st, path))
    sent = []
    bot = TelegramBot("T", e, api=lambda m, p=None: sent.append((m, p)) or {"ok": True})
    s = e.open("web:a", "web")
    r = e.on_text(s, "I want to be a frontend developer in 8 months, about 10 hours a week, no budget, unreliable internet, old laptop. I like short videos.")
    for _ in range(10):
        if not r.choices or not r.choices[0].id.startswith("ans:"):
            break
        r = e.on_choice(s, r.choices[0].id)
    e.on_choice(s, "community:join"); e.on_text(s, "Ada_01"); e.on_text(s, "1234")
    r = e.on_choice(s, "community:vis:yes")
    r = e.on_choice(s, "community:noteskip")
    assert "https://t.me/+RealLink" in r.messages[-1]                                          # joining leads to a real, joinable group
    code = e.on_choice(s, "community:link").messages[0].split("/link ")[1].split()[0]
    bot.handle_update({"update_id": 1, "message": {"chat": {"id": 11, "type": "private"}, "text": f"/link {code}"}})
    assert "https://t.me/+RealLink" in sent[-1][1]["text"]
    sent.clear()
    bot.handle_update({"update_id": 2, "message": {"chat": {"id": -100, "type": "supergroup"}, "text": "hello everyone"}})
    assert sent == []                                                                          # no chatter in the community group
    bot.handle_update({"update_id": 3, "message": {"chat": {"id": -100, "type": "supergroup"}, "text": "/chatid"}})
    assert "-100" in sent[-1][1]["text"]
    bot.handle_update({"update_id": 4, "message": {"chat": {"id": -100, "type": "supergroup"}, "new_chat_members": [{"first_name": "Chi"}]}})
    assert "Welcome Chi" in sent[-1][1]["text"]


# ------------------------------------------------------------------ progress monitoring
def test_progress_credits_time_in_order_and_reports_status():
    pw = build_pathway(REG.packs["web_frontend"], "frontend_developer", BASE)
    now = time.time()
    ev = lambda mins, days_ago: {"ts": now - days_ago * 86400, "kind": "study", "payload": json.dumps({"minutes": mins})}
    p = summarize(pw, [ev(600, 1)], set(), now - 14 * 86400, now)
    assert p["steps"][0]["status"] == "in progress" and p["hours_logged"] == pytest.approx(10) and p["status"] in ("behind plan", "on track")
    done = summarize(pw, [], {pw.steps[0].skill_id, pw.steps[1].skill_id}, now, now)
    assert done["steps"][0]["status"] == "done" and done["next_step"].skill_id == pw.steps[2].skill_id and done["status"] == "just started"
    streak = summarize(pw, [ev(30, d) for d in range(4)], set(), now - 5 * 86400, now)
    assert streak["streak"] == 4 and streak["week_minutes"] == 120
    gap = summarize(pw, [ev(30, 6), ev(30, 5)], set(), now - 5 * 86400, now)
    assert gap["streak"] == 0                                                                  # an old streak does not count
    assert "Progress:" in text_summary(p)


def test_progress_needs_an_account_then_saves_logs_and_restores_the_plan_later():
    e = Engine(provider=RulesProvider(), storage=Storage(":memory:"))
    s = e.open("web:1", "web")
    r = e.on_text(s, "I want to be a frontend developer in 8 months, about 10 hours a week, no budget, unreliable internet, old laptop. I like short videos.")
    for _ in range(10):
        if not r.choices or not r.choices[0].id.startswith("ans:"):
            break
        r = e.on_choice(s, r.choices[0].id)
    download = e.on_choice(s, "plan:download")
    assert download.attachments and download.attachments[0].filename == "domainbridge-learning-plan.md"
    assert b"# Learning plan:" in download.attachments[0].data and b"Complete when:" in download.attachments[0].data
    r = e.on_choice(s, "progress")
    assert {c.id for c in r.choices} == {"community:join", "community:signin", "menu"} and "nickname and PIN" in r.messages[0]
    e.on_choice(s, "community:join"); e.on_text(s, "Ada_01"); e.on_text(s, "1234"); e.on_choice(s, "community:vis:no")
    assert e.community.member("m:ada_01")["buddy_opt"] == 0                                    # private account
    r = e.on_choice(s, "progress")
    assert {c.id for c in r.choices} >= {"progress:log:15", "progress:step"}
    e.on_choice(s, "progress:log:60")
    r = e.on_choice(s, "progress:step")
    assert "complete" in r.messages[0] and e.progress_data(s)["steps"][0]["status"] == "done"
    assert e.progress_data(s)["hours_logged"] == pytest.approx(1)
    # a new device: sign in and get the plan and progress back
    t = e.open("web:2", "web")
    e.on_choice(t, "community:signin"); e.on_text(t, "Ada_01")
    r = e.on_text(t, "1234")
    assert "restored your saved plan" in r.messages[0] and t.store.goal_role == "frontend_developer" and t.store.values()["hours_per_week"] == 10
    assert e.progress_data(t)["steps"][0]["status"] == "done" and any("Progress:" in m for m in r.messages)
    e.on_choice(t, "community:leave")
    assert e.storage.load_profile("m:ada_01") is None and e.storage.completed_skills("m:ada_01") == set()      # leaving deletes everything


def test_skill_check_records_self_assessed_levels_and_updates_saved_plan():
    e = Engine(provider=RulesProvider(), storage=Storage(":memory:"))
    s = e.open("web:skill-check", "web")
    r = e.on_text(s, "I want to be a frontend developer in 8 months, about 10 hours a week, no budget, unreliable internet, old laptop.")
    for _ in range(12):
        if s.pathway:
            break
        answer = next((c for c in r.choices if c.id.startswith("ans:")), None)
        if not answer:
            break
        r = e.on_choice(s, answer.id)
    e.on_choice(s, "community:join"); e.on_text(s, "Learner02"); e.on_text(s, "5678"); e.on_choice(s, "community:vis:no")
    r = e.on_choice(s, "progress:test")
    assert s.pending["kind"] == "progress_test" and "self-assessment" in r.messages[0]
    assert {c.id for c in r.choices} == {"progress:rate:0", "progress:rate:1", "progress:rate:2", "progress:rate:3"}
    skills = list(s.pending["skills"])
    for index, level in enumerate((2, 1, 3)):
        r = e.on_choice(s, f"progress:rate:{level}")
        if index < len(skills) - 1:
            assert s.pending["kind"] == "progress_test"
    assert s.pending is None and "self-reported estimates" in r.messages[-1]
    assert [s.store.values()[f"skill:{sid}"] for sid in skills] == [2, 1, 3]
    assert e.storage.load_profile("m:learner02")


def test_private_members_are_not_offered_as_buddies():
    e = Engine(provider=RulesProvider(), storage=Storage(":memory:"))
    p = {"tz": "Africa/Lagos", "time_of_day": "evening"}
    for alias, vis in (("Ada", True), ("Bayo", False)):
        e.community.join(alias, "1234", "frontend_developer", p, 8)
        e.storage.update_member(e.community.key_for(alias), buddy_opt=int(vis))
    e.community.join("Chi", "1234", "frontend_developer", p, 8)
    assert [m["alias"] for m in e.community.buddy_candidates("m:chi")] == ["Ada"]


def test_read_aloud_button_cannot_be_used_for_script_injection():
    evil = "It's a trap\"><script>alert(1)</script> & more"
    html_ = voice.speak_button_html(evil)
    assert "<script>" not in html_ and "alert(1)" in html_ and "&lt;script&gt;" in html_            # escaped into a data attribute
    assert html_.count("data-t=\"") == 1 and "SpeechSynthesisUtterance(this.dataset.t)" in html_      # the text is never inside code


# ------------------------------------------------------------------ Telegram Topics (one group, a topic per domain)
def test_topics_are_created_once_saved_and_reused(tmp_path):
    created = []

    def api(method, payload=None):
        if method == "createForumTopic":
            created.append(payload["name"])
            return {"ok": True, "result": {"message_thread_id": 100 + len(created)}}
        if method == "getChat":
            return {"ok": True, "result": {"is_forum": True}}
        return {"ok": True, "result": {"status": "administrator", "can_manage_topics": True}}
    assert groupsetup.forum_status(api, -1001, 7) == (True, True)
    labels = {"web_frontend": "Frontend", "cybersecurity": "Cybersecurity"}
    topics, errs = groupsetup.create_topics(api, -1001, labels)
    assert errs == [] and len(created) == 7 and set(topics["domains"]) == set(labels) and "announcements" in topics["general"]
    again, _ = groupsetup.create_topics(api, -1001, labels, existing=topics)
    assert len(created) == 7 and again == topics                                              # a re-run never duplicates topics
    path = tmp_path / "community.json"
    path.write_text(json.dumps({"homes": {"all": {"telegram": "https://t.me/+x"}}, "directory": []}))
    groupsetup.write_topics(path, -1001, topics)
    homes = json.loads(path.read_text())["homes"]
    assert homes["web_frontend"]["telegram_topic_id"] == str(topics["domains"]["web_frontend"]) and homes["all"]["telegram_chat_id"] == "-1001"
    bad, errs = groupsetup.create_topics(lambda m, p=None: {"ok": False, "description": "not enough rights to manage topics"}, -1001, labels)
    assert errs and bad["domains"] == {}


def test_weekly_prompts_go_to_each_domains_own_topic_in_the_shared_group(tmp_path):
    from core import notifications
    from core.community import Community
    path = tmp_path / "community.json"
    data = json.loads(open(config.COMMUNITY_PATH).read())
    # Live community config can contain additional topic ids; keep this fixture
    # intentionally scoped to announcements and the two topics under test.
    for domain_id, home in data["homes"].items():
        if domain_id not in {"all", "web_frontend", "cybersecurity"}:
            home["telegram_topic_id"] = ""
    data["homes"]["all"].update({"telegram": "https://t.me/+x", "telegram_chat_id": "-1009876", "telegram_topic_id": "11"})
    data["homes"]["web_frontend"]["telegram_topic_id"] = "22"
    data["homes"]["cybersecurity"]["telegram_topic_id"] = "33"
    path.write_text(json.dumps(data))
    st = Storage(":memory:")
    e = Engine(provider=RulesProvider(), storage=st, community=Community(REG, st, path))
    out = []
    monday = time.mktime((2026, 12, 14, 9, 0, 0, 0, 0, 0))
    stats = notifications.tick(e, lambda chat, reply: out.append((chat, reply.thread_id, reply.messages[0])) or True, now=monday)
    threads = {t for _, t, _ in out}
    assert stats["weekly"] == 3 and threads == {11, 22, 33} and all(c == "-1009876" for c, _, _ in out)      # only domains with a topic, plus announcements
    assert any("Focus skill" in m for c, t, m in out if t == 22) and any("New week" in m and "topic" in m for c, t, m in out if t == 11)
    assert notifications.tick(e, lambda c, r: True, now=monday + 600)["weekly"] == 0
    home = e.community.home_for("web_frontend")
    assert home["link"] == "https://t.me/+x" and home["topic_link"] == "https://t.me/c/9876/22"            # members get a deep link to their topic
    assert e.community.home_for("devops_cloud")["topic_link"] is None


def test_telegram_sender_posts_into_the_topic_and_chatid_reports_it():
    from channels.telegram import TelegramBot
    from core.engine import Reply
    sent = []
    bot = TelegramBot("T", Engine(provider=RulesProvider(), storage=Storage(":memory:")), api=lambda m, p=None: sent.append((m, p)) or {"ok": True})
    bot.send("-100", Reply(messages=["hi"], thread_id=22))
    assert sent[-1][1]["message_thread_id"] == 22
    bot.handle_update({"update_id": 1, "message": {"chat": {"id": -100, "type": "supergroup"}, "message_thread_id": 33, "text": "/chatid"}})
    assert "topic's id is 33" in sent[-1][1]["text"] and sent[-1][1]["message_thread_id"] == 33
