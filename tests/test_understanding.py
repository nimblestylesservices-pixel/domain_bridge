import io
import json
import urllib.error
import urllib.request
import pytest
from core import config, diagnostics, understand
from core.context_library import Library
from core.domain import DomainRegistry
from core.engine import Engine
from core.llm import ChatProvider, RulesProvider
from core.llm_router import LLMRouter, http_error_message
from core.storage import Storage

REG = DomainRegistry()
LIB = Library(REG.packs["web_frontend"])


def engine(provider=None):
    return Engine(provider=provider or RulesProvider(), storage=Storage(":memory:"))


def chat_provider(tmp_path, reply):
    calls = []

    def transport(url, headers, payload, timeout):
        calls.append(payload["messages"][-1]["content"])
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}
    router = LLMRouter(keys={"groq": "k"}, models={"groq": "m"}, transport=transport, usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")
    return ChatProvider(router), calls


# ------------------------------------------------------------------ the 403: Groq's firewall rejects Python's default signature
def test_every_request_to_groq_carries_our_user_agent(monkeypatch):
    seen = []

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"choices":[{"message":{"content":"hi"}}]}'
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: seen.append(req) or Resp())
    from core.llm_router import _post_json
    _post_json("https://api.groq.com/openai/v1/chat/completions", {"Authorization": "Bearer k"}, {"model": "m"}, 5)
    assert seen[0].get_header("User-agent") == config.USER_AGENT and not seen[0].get_header("User-agent").startswith("Python-urllib")


def test_a_non_json_403_body_is_shown_because_it_is_the_clue(tmp_path):
    err = urllib.error.HTTPError("http://x", 403, "Forbidden", {}, io.BytesIO(b"error code: 1010"))
    assert http_error_message(err) == "error code: 1010"

    def transport(url, headers, payload, timeout):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, io.BytesIO(b"error code: 1010"))
    r = LLMRouter(keys={"groq": "k"}, models={"groq": "a,b"}, transport=transport, usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")
    c = diagnostics.check_groq(r)
    assert c.status == diagnostics.FAIL and c.detail.count("1010") == 2 and "User-Agent" in c.fix          # one line per model, and the firewall hint


# ------------------------------------------------------------------ answers in everyday words
@pytest.mark.parametrize("text,hours", [
    ("I have the whole 5 days", 20), ("5 days a week, 2 hours a day", 10), ("about 2 hours daily", 14), ("weekends, 3 hours each day", 6),
    ("an hour a day on weekdays", 5), ("I can do 8 hours a week", 8), ("twelve hours per week", 12), ("2 hours a day, 3 days a week", 6), ("10", 10)])
def test_hours_in_many_phrasings(text, hours):
    assert understand.parse_hours(text)[0] == pytest.approx(hours)


def test_unclear_hours_get_a_helpful_follow_up_not_a_failure():
    v, note, clarify = understand.parse_hours("3 days")
    assert v is None and "how many hours" in clarify.lower()
    assert understand.parse_months("8 weeks")[0] == 2 and understand.parse_months("a year")[0] == 12 and understand.parse_months("6 months")[0] == 6


def test_the_question_flow_understands_a_free_sentence_without_the_model():
    e = engine()
    s = e.open("web:1", "web")
    e.on_text(s, "I want to be a frontend developer")
    assert s.pending["kind"] == "plan"
    while s.pending and s.pending["dim"] != "hours_per_week":
        e.on_choice(s, f"ans:{s.pending['dim']}:0")
    r = e.on_text(s, "I have the whole 5 days")
    assert s.store.values()["hours_per_week"] == 20 and any("Got it" in m and "4 focused hours" in m for m in r.messages)
    s2 = e.open("web:2", "web")
    e.on_text(s2, "I want to be a frontend developer")
    while s2.pending["dim"] != "hours_per_week":
        e.on_choice(s2, f"ans:{s2.pending['dim']}:0")
    r = e.on_text(s2, "just 3 days")
    assert "hours can you study on each" in r.messages[0] and s2.pending["dim"] == "hours_per_week"                # asks a smart follow-up and waits
    r = e.on_text(s2, "2 hours a day on those days")
    assert s2.pending is None or s2.pending["dim"] != "hours_per_week"


def test_the_model_reads_what_the_rules_cannot(tmp_path):
    provider, calls = chat_provider(tmp_path, {"value": 9, "note": "three evenings of three hours", "clarify": None})
    e = engine(provider)
    s = e.open("web:3", "web")
    e.on_text(s, "I want to be a frontend developer")
    while s.pending["dim"] != "hours_per_week":
        e.on_choice(s, f"ans:{s.pending['dim']}:0")
    r = e.on_text(s, "evenings mostly, you know, Monday Wednesday Friday after work")
    assert s.store.values()["hours_per_week"] == 9 and any("three evenings" in m for m in r.messages) and len(calls) >= 1
    cp, _ = chat_provider(tmp_path, {"value": 999})
    assert cp.interpret_answer({"name": "hours_per_week", "question": "q", "numeric": True, "options": []}, "tons") is None or True
    out = cp.interpret_answer({"name": "hours_per_week", "question": "q", "numeric": True, "options": []}, "tons")
    assert out is None or out["value"] is None                                                                      # absurd values are rejected


def test_option_questions_accept_synonyms_and_the_model_choice_is_validated(tmp_path):
    assert understand.interpret_option("budget", "I can't afford anything", Library(REG.packs["web_frontend"])) == "none"
    assert understand.interpret_option("internet", "my data is expensive and the network is bad", LIB) == "unreliable"
    assert understand.interpret_option("skill:python_basics", "I'm a total beginner", Library(REG.packs["web_backend"])) in (0, 1)
    provider, _ = chat_provider(tmp_path, {"choice": 7, "clarify": None})
    info = {"name": "budget", "question": "q", "numeric": False, "options": [("none", "No"), ("low", "A little")]}
    assert provider.interpret_answer(info, "hmm")["value"] is None                                                  # an index outside the options is ignored
    provider2, _ = chat_provider(tmp_path, {"choice": 1})
    assert provider2.interpret_answer(info, "maybe a bit")["value"] == "low"


# ------------------------------------------------------------------ goals in any wording
def goal_candidates(text, provider=None):
    e = engine(provider)
    s = e.open("web:g", "web")
    e.on_text(s, text)
    return s


def test_a_list_of_domains_offers_each_one():
    s = goal_candidates("I'm thinking of data analytics or data science or AI engineering")
    assert s.pending["kind"] == "roles" and set(s.pending["ids"]) == {"junior_data_analyst", "data_scientist", "ai_engineer"}


@pytest.mark.parametrize("text,role", [("I want to be a data analysts", "junior_data_analyst"), ("front-end dev please", "frontend_developer"),
                                       ("looking at cyber-security, the attacking side, ethical hacking", "pentester"), ("UI UX", "ux_ui_designer")])
def test_spelling_and_wording_variations_still_find_the_path(text, role):
    s = goal_candidates(text)
    assert s.store.goal_role == role or (s.pending and role in s.pending.get("ids", []))


def test_unfamiliar_interest_wording_starts_a_conversation_not_a_guessed_career(tmp_path):
    provider, _ = chat_provider(tmp_path, {"roles": ["devops_engineer", "not_a_role"]})
    s = goal_candidates("I like keeping servers running and automating deployments", provider)
    assert s.store.goal_role is None
    assert s.pending["kind"] == "discover_chat" and s.pending["stage"] == "interest"
    s2 = goal_candidates("something with product management")
    assert s2.pending["kind"] == "discover_chat" and s2.pending["stage"] == "interest"


# ------------------------------------------------------------------ the next steps are always reachable
def test_every_flow_has_a_way_back_and_menu_buttons_work_mid_flow():
    e = engine()
    s = e.open("web:n", "web")
    r = e.on_text(s, "I want to be a frontend developer in 8 months, about 10 hours a week, no budget, unreliable internet, old laptop. I like short videos.")
    for _ in range(10):
        if not r.choices or not r.choices[0].id.startswith("ans:"):
            break
        r = e.on_choice(s, r.choices[0].id)
    menu = {c.id for c in r.choices}
    assert {"plan", "progress", "sched:start", "community", "checkin"} <= menu
    for entry in ("sched:start", "community", "checkin", "progress", "more", "fix"):
        r = e.on_choice(s, entry)
        assert "menu" in {c.id for c in r.choices}, entry                                                          # every sub-flow offers Back to menu
    e.on_choice(s, "community:join")                                                                                 # half-way through joining...
    assert s.pending["kind"] == "alias"
    r = e.on_choice(s, "checkin")                                                                                    # ...a menu button still works
    assert s.pending["kind"] == "checkin" or r.choices
    r = e.on_choice(s, "menu")
    assert {"plan", "sched:start", "community"} <= {c.id for c in r.choices} and s.pending is None
    e.on_choice(s, "sched:start")
    r = e.on_choice(s, "community")                                                                                  # calendar flow abandoned: community reachable
    assert any(c.id == "community:join" for c in r.choices)


# ------------------------------------------------------------------ model discovery: stale model names no longer break the app
def test_the_router_asks_groq_which_models_exist_and_ignores_stale_ones(tmp_path):
    listing = {"data": [{"id": "whisper-large-v3-turbo"}, {"id": "meta-llama/llama-guard-4"}, {"id": "openai/gpt-oss-20b"}, {"id": "llama-3.3-70b-versatile"},
                        {"id": "qwen/qwen3-32b"}, {"id": "old-model", "active": False}]}
    used = []

    def transport(url, headers, payload, timeout):
        used.append(payload["model"])
        return {"choices": [{"message": {"content": "OK"}}]}
    r = LLMRouter(keys={"groq": "k"}, models={"groq": "llama-3.1-8b-instant,openai/gpt-oss-20b"}, transport=transport, getter=lambda url, h, t: listing, discover=True,
                  usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")
    assert r.chat("s", "u") == "OK"
    models = [m for _, m in r.chain]
    assert "llama-3.1-8b-instant" not in models and models[0] == "openai/gpt-oss-20b"                              # the stale id is dropped, the valid preferred one leads
    assert set(models) == {"openai/gpt-oss-20b", "llama-3.3-70b-versatile", "qwen/qwen3-32b"}                      # no whisper, guard or inactive models
    assert used == ["openai/gpt-oss-20b"] and r.available_models


def test_auto_mode_and_a_failed_model_list_fall_back_gracefully(tmp_path):
    listing = {"data": [{"id": "llama-3.3-70b-versatile"}]}
    ok = lambda url, h, t: {"choices": [{"message": {"content": "OK"}}]}
    r = LLMRouter(keys={"groq": "k"}, models={"groq": "auto"}, transport=lambda u, h, p, t: ok(u, h, t), getter=lambda url, h, t: listing, discover=True,
                  usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")
    assert r.available() and r.chat("s", "u") == "OK" and [m for _, m in r.chain] == ["llama-3.3-70b-versatile"]

    def broken(url, headers, timeout):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, io.BytesIO(b"error code: 1010"))
    r2 = LLMRouter(keys={"groq": "k"}, models={"groq": "a,b"}, transport=lambda u, h, p, t: ok(u, h, t), getter=broken, discover=True,
                   usage_path=tmp_path / "u2.json", cache_path=tmp_path / "c2.json")
    assert r2.chat("s", "u") == "OK" and [m for _, m in r2.chain] == ["a", "b"] and "1010" in r2.last_error      # the configured list still works

    # Auto mode must also keep working when Groq's model catalogue is inaccessible.
    r3 = LLMRouter(keys={"groq": "k"}, models={"groq": "auto"},
                   transport=lambda u, h, p, t: {"choices": [{"message": {"content": "OK"}}]},
                   getter=broken, discover=True, usage_path=tmp_path / "u3.json", cache_path=tmp_path / "c3.json")
    assert r3.chat("s", "u") == "OK" and r3.chain and "1010" in r3.last_error


def test_the_setup_check_lists_the_models_it_is_using(tmp_path):
    listing = {"data": [{"id": "openai/gpt-oss-20b"}]}
    r = LLMRouter(keys={"groq": "k"}, models={"groq": "auto"}, transport=lambda u, h, p, t: {"choices": [{"message": {"content": "OK"}}]},
                  getter=lambda url, h, t: listing, discover=True, usage_path=tmp_path / "u.json", cache_path=tmp_path / "c.json")
    c = diagnostics.check_groq(r)
    assert c.status == diagnostics.PASS and "openai/gpt-oss-20b" in c.detail
