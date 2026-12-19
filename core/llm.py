"""LLM provider interface (blueprint 11.1: Groq behind a replaceable interface).

RulesProvider needs no API key and is fully deterministic, so tests and demos are reproducible.
GroqProvider proposes structured updates; every proposal is validated against the context
library AND must quote text the learner actually wrote. LLM output is never trusted blindly."""
import json
import re
from . import config
from .schemas import ContextUpdate

WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
            "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}

SKILL_KEYWORDS = {
    "spreadsheets_basic": ["excel", "spreadsheet", "google sheets", "sheets"],
    "sql_basics": ["sql", "mysql", "postgres"],
    "python_basics": ["python"],
    "data_viz_bi": ["power bi", "powerbi", "tableau", "looker", "dashboard"],
    "stats_basics": ["statistics", "stats"],
    "js_basics": ["javascript", "js"],
    "html_css": ["html", "css"],
    "git_basics": ["git", "github"],
    "figma_basics": ["figma"],
    "linux_cli": ["linux", "command line", "terminal"],
    "networking_basics": ["networking", "tcp/ip"],
    "design_tool_basics": ["canva", "photoshop", "photopea"],
}

PATTERNS = {
    "budget": [
        ("none", r"no budget|zero budget|can'?t afford|cannot afford|only free|free only|free (?:resources|courses)|no money|don'?t want to pay|unable to pay|can'?t pay|cannot pay"),
        ("low", r"small budget|low budget|little money|limited budget|cheap"),
        ("medium", r"medium budget|moderate budget|willing to pay|can pay|have a budget"),
    ],
    "internet": [
        ("offline_mostly", r"no internet|mostly offline|rarely online|little internet|offline"),
        ("unreliable", r"unreliable (?:internet|network)|(?:internet|network|data|wifi) (?:is |are )?(?:poor|slow|unstable|unreliable|expensive|bad|not (?:good|stable|reliable))|poor (?:network|internet)|expensive (?:data|internet)|intermittent|bad (?:network|internet)|slow (?:network|internet)"),
        ("reliable", r"(?:stable|reliable|good|fast|fibre|fiber) (?:internet|wifi|wi-fi|network)|internet (?:is )?(?:stable|reliable|good|fast)"),
    ],
    "device": [
        ("phone_only", r"only (?:have |use )?(?:a )?(?:phone|smartphone)|phone only|just (?:a )?phone|mobile only|no laptop"),
        ("old_laptop", r"(?:old|older|slow|low[- ]spec|second[- ]hand) laptop|laptop (?:is )?(?:old|slow)"),
        ("good_laptop", r"(?:good|modern|new|decent|powerful|fast) laptop|macbook"),
    ],
    "electricity": [
        ("unstable", r"power (?:cuts?|outages?|failures?)|(?:light|power) (?:goes|is) off|electricity (?:is )?(?:unstable|unreliable|poor|bad)|nepa|load[- ]?shedding|generator|unstable (?:power|electricity)|no (?:light|electricity)"),
        ("stable", r"(?:stable|reliable|constant) (?:power|electricity|light)"),
    ],
    "session_length_pref": [
        ("short", r"short (?:videos?|lessons?|clips?|sessions?|bursts?)|bite[- ]?sized|micro[- ]?learning|\b(?:5|five|10|ten|15)[- ]?(?:min|minute)s?\b|few minutes|quick lessons?"),
        ("long", r"long (?:sessions?|lectures?|study sessions?)|(?:hours|2 hours|3 hours) (?:at a time|straight)|deep[- ]dive sessions?"),
        ("medium", r"\b(?:30|45)[- ]?(?:min|minute)s?\b|half an hour"),
    ],
    "format_pref": [
        ("short_video", r"short (?:videos?|clips)|reels|tiktok|youtube shorts"),
        ("long_course", r"long (?:video )?courses?|lectures|bootcamp"),
        ("interactive", r"hands[- ]on|practice|exercises|interactive|learn by doing"),
        ("project", r"build(?:ing)? (?:projects?|things)|real projects?"),
        ("reading", r"reading|articles|books|text-based"),
    ],
    "completion_history": [
        ("drops_long", r"(?:fall|fell|falls)s? (?:asleep|off)|sleep(?:ing)? off|get(?:s)? bored|never finish|don'?t finish|can'?t finish|drop(?:ped)? (?:out|off)|abandon|lose interest|can'?t focus|long courses?.{0,40}(?:sleep|bored|drop|boring|quit)"),
        ("finishes_short", r"(?:finish(?:ed)?|complete(?:d)?|stick(?:s)? with|do well (?:with|in)) (?:short|small|quick)\b|short (?:videos?|lessons?).{0,40}(?:finish|stick|work)"),
        ("finishes_long", r"(?:finish(?:ed)?|complete(?:d)?) (?:long|full)(?: courses?)?|do well (?:with|in) long|long courses? (?:work|suit)s? (?:me|for me)"),
    ],
    "learning_approach": [
        ("concept_first", r"understand (?:it |the concept |the idea |the theory )?first|concept first|theory first|need to understand|explain(?:ed)? (?:it )?first"),
        ("practice_first", r"jump (?:in|straight)|try (?:it )?first|practice first|learn by (?:doing|trying)|hands[- ]on first|just try"),
    ],
    "motivation_style": [
        ("streaks", r"streaks?|daily (?:goal|habit)"),
        ("visible_progress", r"(?:see|track(?:ing)?|visible) (?:my )?progress|progress bars?|badges"),
        ("deadlines", r"deadlines?|due dates?"),
        ("accountability", r"accountab|study (?:buddy|group|partner)|mentor|coach"),
    ],
}


def _num(s):
    f = float(s)
    return int(f) if f == int(f) else f


def extract_rules(text):
    t = text.lower()
    ups = []

    def add(dim, val, quote, conf=0.75, ev="self_reported"):
        ups.append(ContextUpdate(dim, val, ev, conf, quote))

    m = (re.search(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\s*(?:a|per|/|each|every)\s*week", t)
         or re.search(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?)\s*weekly", t))
    if m:
        add("hours_per_week", _num(m.group(1)), m.group(0))
    elif re.search(r"hour|hrs|minutes", t):
        from .understand import parse_hours
        v, _note, _clar = parse_hours(text, assume=False)
        if v is not None:
            add("hours_per_week", _num(str(v)), "hour")
    m = re.search(r"(\d+)\s*(?:months?|mos?)\b", t)
    if m:
        add("timeframe_months", int(m.group(1)), m.group(0))
    else:
        m = re.search(r"\b(" + "|".join(WORD_NUM) + r")\s+months?", t)
        if m:
            add("timeframe_months", WORD_NUM[m.group(1)], m.group(0))
        elif re.search(r"\b(?:a|one|1) year\b|within a year", t):
            add("timeframe_months", 12, "a year")

    for dim, options in PATTERNS.items():
        hits = [(val, re.search(rx, t)) for val, rx in options]
        hits = [(v, m) for v, m in hits if m]
        if hits:
            val, m = hits[0]
            add(dim, val, m.group(0), 0.75 if len(hits) == 1 else 0.55)

    for sentence in re.split(r"[.;!?\n]| but | although |, however", t):
        for skill, kws in SKILL_KEYWORDS.items():
            kw = next((k for k in kws if re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", sentence)), None)
            if not kw:
                continue
            if re.search(r"\b(?:no|zero|never|nothing|haven'?t|hasn'?t)\b|not (?:know|used|familiar)|don'?t know|no experience", sentence):
                level, conf, ev = 0, 0.75, "self_reported"
            elif re.search(r"comfortable|proficient|advanced|strong|good at|confident|experienced|use (?:it )?daily", sentence):
                level, conf, ev = 2, 0.75, "self_reported"
            elif re.search(r"beginner|basic|a little|some|little|learning|started|familiar|know|used", sentence):
                level, conf, ev = 1, 0.75, "self_reported"
            else:
                level, conf, ev = 1, 0.5, "inferred"
            add(f"skill:{skill}", level, kw, conf, ev)
    return ups


def validate_updates(raw_updates, text, library):
    """Keep only updates whose dimension/value are valid AND whose quote appears in the learner's text."""
    out, low = [], text.lower()
    for u in raw_updates or []:
        try:
            dim, val, quote = u["dimension"], u["value"], str(u.get("quote", "")).lower().strip()
        except (KeyError, TypeError):
            continue
        if not quote or quote not in low or not library.valid(dim, val):
            continue
        d = library.get(dim)
        if d.numeric:
            val = _num(val)
        out.append(ContextUpdate(dim, val, "self_reported", 0.75, quote))
    return out


BEGINNER_WORDS = ("beginner", "beginners", "introduction", "intro", "basics", "crash course", "tutorial", "for beginners", "full course", "from scratch", "learn")
BAD_WORDS = ("reaction", "podcast", "live stream", "livestream", "vlog", "shorts", "interview with", "news", "review of")
STORY_FOLLOWUP = ("Thanks for sharing that — it gives me useful context, but I don't want to guess what it means for you. "
                   "Which part did you enjoy or feel good at: writing or choosing the words, creating something, talking with people, "
                   "planning and arranging things, tracking what worked, solving practical problems, or something else? Tell me in your own words.")
DISCOVERY_INVITATION = ("That’s a good place to start. Tech has many different kinds of work, and you don’t need to know the job titles yet. "
                        "We can explore what might suit you, without assuming anything from your background. If you’re ready, say **continue** and I’ll ask about things you enjoy doing.")


def _tokens(text):
    return {w for w in re.findall(r"[a-z0-9+#.]+", text.lower()) if len(w) > 2}


def rules_judge(skill_query, candidates):
    """Deterministic relevance: title overlap with the query plus a beginner-friendly bonus. 0..1."""
    q = _tokens(skill_query)
    out = {}
    for c in candidates:
        t = c["title"].lower()
        overlap = len(q & _tokens(t)) / max(len(q), 1)
        bonus = 0.25 if any(w in t for w in BEGINNER_WORDS) else 0.0
        pen = 0.4 if any(w in t for w in BAD_WORDS) else 0.0
        rel = max(0.0, min(1.0, 0.75 * overlap + bonus - pen))
        why = "title matches the topic" + (" and is aimed at beginners" if bonus else "")
        out[c["id"]] = (rel, why)
    return out


def validate_ratings(raw, candidates):
    """Accept an LLM rating only for ids that were in the candidate list: it cannot invent resources."""
    ids = {c["id"] for c in candidates}
    out = {}
    for r in (raw or []):
        try:
            rid, rel = str(r["id"]), float(r["relevance"])
        except (KeyError, TypeError, ValueError):
            continue
        if rid in ids:
            out[rid] = (max(0.0, min(1.0, rel)), str(r.get("reason", ""))[:160])
    return out


def validate_traits(raw, text):
    from .discovery import TRAITS
    out = {}
    for t, v in (raw or {}).items():
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if t in TRAITS and -1 <= v <= 2:
            out[t] = v
    return out


class RulesProvider:
    name = "rules"

    def extract(self, text, library=None):
        return extract_rules(text)

    def simplify(self, text):
        return None

    def phrase(self, question, history=None):
        """Rewrite a question conversationally. Rules mode keeps the hand-written wording."""
        return question

    def interpret_interests(self, text, force_model=False):
        from .discovery import interpret_text
        return interpret_text(text)

    def discovery_invitation(self, text):
        return DISCOVERY_INVITATION

    def discovery_card(self, question, context="", previous_answers=None):
        """Build a guided card from the learner's own conversation; keep option order and scoring intact."""
        labels = [label for label, _ in question["options"]]
        text = question["text"]
        if context.strip():
            snippet = re.sub(r"\s+", " ", context.strip().splitlines()[-1])[:220].rstrip(" .")
            if snippet:
                if question.get("id") == "context_bridge":
                    text = f"You mentioned {snippet}. For that activity, which part would you most enjoy taking on next?"
                else:
                    focus = (previous_answers or [])[-1].get("answer") if previous_answers else None
                    if focus:
                        text = f"You chose {focus}. Keeping in mind {snippet}, what kind of task would you like to explore next?"
                    else:
                        text = f"Thinking about {snippet}, which kind of task would you most like to try next?"
                    trait_words = {
                        "visual": "Choosing the style, wording or small details",
                        "logic": "Planning the steps and solving practical problems",
                        "security": "Checking accuracy, safety and what could go wrong",
                        "data": "Tracking what worked and noticing patterns",
                        "empathy": "Talking with people and understanding what they need",
                        "interactive": "Making something people can use or interact with",
                    }
                    contextual = []
                    for _, deltas in question["options"]:
                        ranked = sorted(((float(value), trait) for trait, value in deltas.items() if value > 0), reverse=True)
                        contextual.append(trait_words[ranked[0][1]] if ranked else "I'm not sure yet")
                    labels = contextual
        return {"text": text, "options": labels}

    def story_followup(self, text):
        """Invite one open-ended detail instead of forcing an ambiguous story into a menu."""
        return STORY_FOLLOWUP

    def judge_resources(self, skill_query, learner_summary, candidates):
        return rules_judge(skill_query, candidates)

    def judge_batch(self, learner_summary, groups):
        return {sid: rules_judge(q, c) for sid, (q, c) in groups.items()}

    def interpret_answer(self, info, text):
        """Model-assisted reading of an answer. Rules mode has none: returns None."""
        return None

    def match_roles(self, text, roles):
        return []


class ChatProvider(RulesProvider):
    """Rules first, model second. The model is only called when it adds value, because free quotas are tiny:
    extraction (only if rules found nothing in a long message), interests (only if keywords found nothing),
    rating videos (ONE batched call per plan), optional rewording of questions, optional plain-language rewrite."""

    def __init__(self, router):
        self.router = router
        self.name = "llm"

    def _json(self, system, user, temperature=0):
        out = self.router.chat(system, user, json_mode=True, temperature=temperature)
        if not out:
            return None
        try:
            return json.loads(out)
        except ValueError:
            m = re.search(r"\{.*\}", out, re.S)
            try:
                return json.loads(m.group(0)) if m else None
            except ValueError:
                return None

    def extract(self, text, library=None):
        ups = extract_rules(text)
        if ups or len(text) < 40 or library is None:
            return ups
        schema = {n: ([v for v, _ in d.options] if not d.numeric else "number") for n, d in library.dims.items()}
        data = self._json("You extract learner context from a message. Return ONLY JSON: "
                          '{"updates":[{"dimension":str,"value":any,"quote":str}]}. Use only these dimensions and allowed values: '
                          + json.dumps(schema) + ". 'quote' must be an exact phrase copied from the message. Skill dimensions use levels 0 (none), 1 (beginner), 2 (comfortable). "
                          "Do not guess. If nothing is stated, return an empty list.", text)
        return validate_updates((data or {}).get("updates"), text, library) or ups

    def phrase(self, question, history=None):
        if not config.LLM_PHRASE:
            return question
        out = self.router.chat("You are a warm, curious guide helping someone choose a path in tech. Rewrite the question in one or two short, friendly, plain sentences. "
                               "Keep the exact meaning. Do not add facts, options or advice. No emojis. Reply with the question only.", question, temperature=0.5)
        out = (out or "").strip()
        return out if 10 < len(out) <= 320 else question

    def discovery_card(self, question, context="", previous_answers=None):
        if not context.strip():
            return super().discovery_card(question, context, previous_answers)
        options = [label for label, _ in question["options"]]
        payload = {
            "learner_context": context[-1800:],
            "earlier_guided_answers": (previous_answers or [])[-5:],
            "question_intent": question["text"],
            "option_labels_in_required_order": options,
        }
        prompt = (
            "You are continuing a friendly career-discovery conversation. The learner has already shared personal context; "
            "do not restart with a generic quiz. Build the card around the actual activity or interest they described. "
            "Reframe the scenario from scratch when needed: do not ask about a free afternoon, app, headline, code, hacker, or other generic example "
            "unless it connects to their context. Ask what part they enjoyed, how they would approach it, or what they would like to try next. "
            "Use question_intent only to preserve the distinction the answers are meant to reveal. Use only details in the context; do not infer ability, "
            "identity, or a career. Preserve the number/order of options and keep each option's underlying meaning so its original scoring remains valid. "
            "Make option wording fit the learner's activity when possible. Use plain everyday language, avoid jargon, and do not recommend a career. "
            "Return ONLY JSON with exactly this shape: {\"question\":\"...\",\"options\":[\"...\", \"...\"]}. "
            "Keep the question under 45 words and each option under 22 words."
        )
        data = self._json(prompt, json.dumps(payload, ensure_ascii=False), temperature=0.35)
        text = str((data or {}).get("question", "")).strip()
        labels = (data or {}).get("options")
        if (not text or len(text) > 360 or "?" not in text or not isinstance(labels, list)
                or len(labels) != len(options)
                or any(not isinstance(label, str) or not label.strip() or len(label) > 150 for label in labels)):
            return super().discovery_card(question, context, previous_answers)
        return {"text": text, "options": [label.strip() for label in labels]}

    def discovery_invitation(self, text):
        prompt = (
            "You are a warm, non-judgmental tech career guide. The person is unsure and may doubt that tech is for them. "
            "Acknowledge what they said in one short sentence, explain gently that tech has many kinds of work and they do not need to know job titles yet, "
            "then invite them to say 'continue' when ready. Do not recommend a career, pressure them, or infer ability from family, income, location, or culture. "
            "Maximum 60 words."
        )
        answer = (self.router.chat(prompt, text, temperature=0.4, max_tokens=150) or "").strip()
        if 20 <= len(answer) <= 420 and "continue" in answer.lower():
            return answer
        return DISCOVERY_INVITATION

    def story_followup(self, text):
        prompt = (
            "You are a warm career guide. The learner has shared a personal story, not chosen a career. "
            "Respond with one brief acknowledgment and ONE open-ended follow-up question (maximum 55 words). "
            "Ask what they personally enjoyed, did often, or found satisfying. Do not assign a career or infer ability, "
            "intelligence, ambition, or interests from their family, income, location, culture, or background. "
            "Do not show a multiple-choice menu. Invite them to answer naturally."
        )
        answer = (self.router.chat(prompt, text, temperature=0.4, max_tokens=140) or "").strip()
        if 20 <= len(answer) <= 450 and "?" in answer:
            return answer
        return STORY_FOLLOWUP

    def interpret_interests(self, text, force_model=False):
        from .discovery import interpret_text
        got = interpret_text(text)
        if got or (len(text) < 25 and not force_model):
            return got
        from .discovery import TRAITS
        data = self._json("Read what the person says about their interests. Return ONLY JSON mapping any of these traits to a score from 0 to 2: "
                          + json.dumps(list(TRAITS)) + ". Score only what is clearly stated. Return {} if nothing.", text)
        return validate_traits(data, text) or got

    def judge_batch(self, learner_summary, groups):
        """groups: {skill_id: (query, candidates)} -> {skill_id: {video_id: (relevance, reason)}}. One model call for all skills."""
        base = {sid: rules_judge(q, c) for sid, (q, c) in groups.items()}
        if not groups:
            return base
        payload = {"learner": learner_summary, "topics": {sid: {"topic": q, "candidates": c} for sid, (q, c) in groups.items()}}
        data = self._json("You rate candidate learning videos for a specific learner. Return ONLY JSON: "
                          '{"ratings":[{"id":str,"relevance":number 0..1,"reason":str under 20 words}]}. '
                          "Rate only ids from the lists. Prefer beginner-friendly, clear, recent, on-topic videos that fit the learner. Penalise off-topic, advanced or promotional ones.",
                          json.dumps(payload))
        raw = (data or {}).get("ratings")
        for sid, (q, cands) in groups.items():
            base[sid].update(validate_ratings(raw, cands))
        return base

    def interpret_answer(self, info, text):
        """info: {name,label,question,numeric,options:[(value,label)]} -> {'value','note','clarify'} or None."""
        if info["numeric"]:
            unit = {"hours_per_week": "total study hours per week", "timeframe_months": "months"}.get(info["name"], "a number")
            data = self._json(f"The learner was asked: \"{info['question']}\". Convert their reply into {unit}. "
                              "Do the arithmetic (for example 5 days with 2 hours a day is 10 hours a week). If they say they are free all day, assume 4 focused hours a day. "
                              'Return ONLY JSON: {"value": number or null, "note": short explanation or null, "clarify": one short friendly follow-up question or null}. '
                              "Use clarify only when the reply truly lacks the information.", text)
            if data and isinstance(data.get("value"), (int, float)) and 0 < data["value"] <= (60 if info["name"] == "hours_per_week" else 36):
                v = data["value"]
                return {"value": int(v) if float(v).is_integer() else round(float(v), 1), "note": (data.get("note") or None), "clarify": None}
            return {"value": None, "note": None, "clarify": (data or {}).get("clarify")} if data else None
        opts = [{"index": i, "meaning": lab} for i, (_, lab) in enumerate(info["options"])]
        data = self._json(f"The learner was asked: \"{info['question']}\". Pick the option that best matches their reply. Options: {json.dumps(opts)}. "
                          'Return ONLY JSON: {"choice": option index or null, "clarify": one short friendly follow-up question or null}. Use null only if the reply does not answer the question.', text)
        if data is None:
            return None
        ch = data.get("choice")
        if isinstance(ch, int) and 0 <= ch < len(info["options"]):
            return {"value": info["options"][ch][0], "note": None, "clarify": None}
        return {"value": None, "note": None, "clarify": data.get("clarify")}

    def match_roles(self, text, roles):
        """roles: [(role_id, name, summary)] -> list of role_ids the learner might mean (validated against the list)."""
        catalogue = [{"id": r, "name": n, "about": a} for r, n, a in roles]
        data = self._json("Match what the learner says they want to do to the careers we support. Return ONLY JSON: "
                          '{"roles": [role ids]} with the 1 to 3 closest matches, best first, or [] if none is even close. Careers: ' + json.dumps(catalogue), text)
        ids = {r for r, _, _ in roles}
        return [r for r in (data or {}).get("roles", []) if r in ids][:3]

    def simplify(self, text):
        return self.router.chat("Rewrite this learning plan in warm, plain language for a beginner. Do not add, remove or change any facts, numbers, resources or weeks.", text, temperature=0.2)


def get_provider(router=None):
    from .llm_router import LLMRouter
    router = router or LLMRouter()
    if config.LLM_PROVIDER != "rules" and router.available():
        return ChatProvider(router)
    return RulesProvider()
