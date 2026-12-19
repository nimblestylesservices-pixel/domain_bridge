"""Conversation engine (the "Guide" agent). The Streamlit app is a thin adapter over it; other channels can be added later.

  engine.open(key, channel) -> Session          (loaded from storage when one exists)
  engine.on_text(session, text) -> Reply
  engine.on_choice(session, choice_id) -> Reply
  engine.command(session, name, arg) -> Reply

A Reply carries messages, tappable choices, file attachments (calendar), and a short text for voice.
The Guide agent lives here (interviews, goal discovery, next-best question); planning is delegated to the
agent graph in core/agents.py; decisions come from deterministic code in core/."""
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from . import config, schedule, understand
from .agents import PlanningAgents
from .audit import AuditLog
from .community import Community, clean_alias
from .context import ContextStore
from .context_library import Library
from . import discovery as discovery_mod
from .discovery import Discovery, question_by_id, TRAITS
from .domain import DomainRegistry
from .linkcheck import LinkChecker
from .llm import RulesProvider, get_provider
from .pathway import diff_pathways, interaction_effects, plain_text
from . import progress as progress_mod
from .questions import next_question

CONTEXT_BRIDGE = getattr(discovery_mod, "CONTEXT_BRIDGE", None)
STORY_CUES = re.compile(r"\b(?:growing up|grew up|when i was|as a child|used to|back then|my parents|my family|in my village|i remember|we would)\b", re.I)
UNCERTAIN_TECH = re.compile(r"\b(?:i don't know|i do not know|not sure|no idea|don't think (?:tech|technology) is for me|not for me|can't see myself in tech|cannot see myself in tech|my uncle|my parent|my family wants me to|someone wants me to learn)\b", re.I)
CONTINUE_WORDS = {"continue", "yes", "ready", "i'm ready", "im ready", "let's continue", "lets continue", "go on", "sure", "okay", "ok", "start"}
CORRECTION = re.compile(r"\b(actually|i meant|correction|sorry|changed? (?:it|that|my)|instead|no longer|not anymore|now i)\b", re.I)
EXAMPLES = {"hours_per_week": "\"2 hours a day, 5 days a week\"", "timeframe_months": "\"6 months\" or \"by the end of the year\"", "budget": "\"free only\" or \"I can pay a little\"",
            "internet": "\"data is expensive\" or \"fibre at home\"", "device": "\"just my phone\" or \"a laptop\""}
NAV_IDS = {"plan", "progress", "sched:start", "more", "community", "checkin", "fix", "menu"}
BACK = ("menu", "Back to menu")
COUNTRY_WORDS = {"NG": re.compile(r"nigeria|lagos|ibadan|abuja|ilorin|kano|port harcourt|enugu|kaduna|\bng\b", re.I)}


@dataclass
class Choice:
    id: str
    label: str


@dataclass
class Attachment:
    filename: str
    data: bytes
    mime: str


@dataclass
class Reply:
    messages: list = field(default_factory=list)
    choices: list = field(default_factory=list)
    attachments: list = field(default_factory=list)
    speak: str = ""
    pathway_changed: bool = False
    thread_id: int = 0                                       # Telegram topic (message_thread_id) for group posts

    def say(self, text):
        self.messages.append(text)
        return self


class Session:
    def __init__(self, key="web", channel="web", meta=None):
        self.key, self.channel, self.meta = key, channel, dict(meta or {})
        self.store = ContextStore()
        self.disc_state = {}
        self.mode, self.pending, self.recs = "start", None, None
        self.raw_texts, self.version = [], 0
        self.story_text, self.story_turns = "", 0
        self.discovery_turns = 0
        self.voice_out = False
        self.prefs = {"tz": config.DEFAULT_TZ, "time_of_day": None, "country": None}
        self.coach_nudged = 0.0
        self.pathway = self.prev_pathway = None            # volatile: rebuilt deterministically from the context
        self.changes, self.interactions, self.live_notes, self.trace = [], [], [], []
        self.pack = self.lib = None


class Engine:
    def __init__(self, registry=None, provider=None, yt=None, storage=None, audit=None, community=None):
        self.registry = registry or DomainRegistry()
        self.provider = provider or get_provider()
        self.yt = yt
        self.storage = storage
        self.audit = audit or AuditLog()
        self.agents = PlanningAgents(self.provider, yt=yt, link_checker=LinkChecker() if yt else None)
        self.base_lib = Library(None)
        self.community = community or Community(self.registry, storage)
        self.notifier = None                                # optional: notifier(member_key, Reply) -> bool (Telegram companion)

    # ------------------------------------------------------------------ sessions
    def open(self, key, channel="web", meta=None):
        d = self.storage.load_session(key) if self.storage else None
        s = self.restore(d, key, channel, meta) if d else Session(key, channel, meta)
        if meta:
            s.meta.update(meta)
        return s

    def save(self, s):
        if self.storage and s.channel != "web":
            self.storage.save_session(s.key, s.channel, self.dump(s))

    def dump(self, s):
        return {"store": s.store.to_dict(), "disc": s.disc_state, "mode": s.mode, "pending": s.pending, "recs": s.recs, "raw_texts": s.raw_texts[-20:],
                "version": s.version, "story_text": s.story_text, "story_turns": s.story_turns,
                "discovery_turns": s.discovery_turns, "voice_out": s.voice_out,
                "prefs": s.prefs, "coach_nudged": s.coach_nudged, "meta": s.meta}

    def restore(self, d, key, channel, meta=None):
        s = Session(key, channel, d.get("meta"))
        s.store = ContextStore.from_dict(d["store"])
        s.disc_state, s.mode, s.pending, s.recs = d.get("disc", {}), d.get("mode", "start"), d.get("pending"), d.get("recs")
        s.raw_texts, s.version, s.voice_out = d.get("raw_texts", []), d.get("version", 0), d.get("voice_out", False)
        s.story_text, s.story_turns = d.get("story_text", ""), d.get("story_turns", 0)
        s.discovery_turns = d.get("discovery_turns", 0)
        s.prefs.update(d.get("prefs", {}))
        s.coach_nudged = d.get("coach_nudged", 0.0)
        if s.store.goal_role:
            s.pack = self.registry.pack_for_role(s.store.goal_role)
            s.lib = Library(s.pack)
        return s

    def _disc(self, s):
        return Discovery(self.registry).load(s.disc_state)

    def _lib(self, s):
        return s.lib or self.base_lib

    # ------------------------------------------------------------------ entry points
    def welcome(self, s):
        out = Reply()
        out.say("Hi, I'm DomainBridge. I help you find a path into tech and build a plan that fits your real life.\n\n"
                "If you know your goal, tell me in your own words, for example: \"I want to become a frontend developer in 8 months, about 10 hours a week, no budget.\" "
                "If you're unsure, you can share a story about something you did, enjoyed, or learned—there's no need to pick a card. I'll ask a natural follow-up, then we can explore a few directions together. "
                "Or tap the button to try guided questions.")
        out.choices = [Choice("explore", "I'm not sure yet, help me explore")]
        return out

    def on_text(self, s, text):
        out = Reply()
        if s.pending and s.pending.get("kind") in ("alias", "pin", "note"):
            return self._finish(s, self._community_text(s, text, out))
        if s.pending and s.pending.get("kind") == "story":
            return self._continue_story(s, text, out)
        if s.pending and s.pending.get("kind") == "discover_chat":
            return self._continue_discovery_chat(s, text, out)
        s.raw_texts.append(text)
        lib = self._lib(s)
        ups = [u for u in self.provider.extract(text, lib) if lib.get(u.dimension)]
        applied, conflicts = s.store.propose(ups)
        self._note_country(s, text)
        if not s.store.goal_role:
            self._ack(s, out, applied, conflicts)
            career_request = re.search(r"\b(?:i want to be|i want to become|i'd like to be|i'd like to become|i want to work as|career as|job as|become a|become an)\b", text, re.I)
            direct = (self.registry.match_roles(text) or self.registry.fuzzy_roles(text)) if career_request else []
            if STORY_CUES.search(text):
                s.story_text, s.story_turns, s.mode = text, 1, "story"
                s.pending = {"kind": "story"}
                out.say(self.provider.story_followup(text))
                return self._finish(s, out)
            if UNCERTAIN_TECH.search(text) and not direct:
                return self._start_discovery(s, out, initial_text=text, awaiting_continue=True)
            interest_cue = re.search(r"\b(?:something with|interested in|thinking about|curious about|i like|i enjoy|i love|i'm drawn to|i am drawn to)\b", text, re.I)
            if interest_cue and not direct:
                traits = self.provider.interpret_interests(text, force_model=True)
                return self._start_discovery(s, out, initial_text=text, traits=traits)
            cands = direct or self._resolve_goal(text)
            if len(cands) == 1:
                self._set_goal(s, out, cands[0], text)
                self._advance(s, out)
            elif len(cands) > 1:
                s.store.role_candidates = cands
                s.pending = {"kind": "roles", "ids": cands}
                out.say("I can guide you on all of those. Which one would you like to start with?" if len(cands) > 2 or " or " in text.lower()
                        else "That could mean a few different paths. Which sounds closest?")
            else:
                traits = self.provider.interpret_interests(text, force_model=True)
                return self._start_discovery(s, out, initial_text=text, traits=traits)
            return self._finish(s, out)

        self._ack(s, out, applied, conflicts, explicit=bool(CORRECTION.search(text)))
        if s.pending and s.pending.get("kind") == "conflict":
            return self._finish(s, out)
        if s.pathway is not None or (s.pending is None and s.mode == "planned"):
            if applied or conflicts:
                self._build(s, "new information in chat")
                out.say(self._changes_text(s))
                out.pathway_changed = True
            else:
                out.say("I didn't catch a change to your plan. Tell me what changed, for example \"I can study 10 hours a week\" or \"my internet is better now\", "
                        "or use the buttons below.")
        elif s.pending and s.pending.get("kind") == "plan":
            dim = s.pending["dim"]
            d = lib.get(dim)
            if not s.store.known(dim):
                res = self._interpret(s, dim, text)
                if res["value"] is not None and lib.valid(dim, res["value"]):
                    s.store.answer(dim, res["value"])
                    if res.get("note"):
                        out.say(f"Got it: {res['note']}.")
                elif res.get("clarify"):
                    out.say(res["clarify"])
                    return self._finish(s, out)
            if s.store.known(dim):
                s.pending = None
                self._advance(s, out)
            else:
                out.say(f"I want to make sure I get this right. {d.question} Tap an option, or answer in your own words, for example {EXAMPLES.get(dim, 'in a short sentence')}. You can also skip it.")
        else:
            self._advance(s, out)
        return self._finish(s, out)

    def _continue_story(self, s, text, out):
        """Keep personal experience conversational before offering structured discovery cards."""
        s.raw_texts.append(text)
        s.story_text = (s.story_text + "\n" + text).strip()
        s.story_turns += 1
        self._note_country(s, text)

        # Only act on an explicit career preference in the learner's new reply.
        direct = self.registry.match_roles(text)
        if not direct and re.search(r"\b(?:i want to be|i want to become|i'd like to be|i'd like to become|i want to work as|career as|job as|become a|become an)\b", text, re.I):
            direct = self.registry.fuzzy_roles(text)
        if len(direct) == 1:
            s.pending = None
            self._set_goal(s, out, direct[0], text)
            self._advance(s, out)
            return self._finish(s, out)
        if len(direct) > 1:
            s.store.role_candidates = direct[:6]
            s.pending = {"kind": "roles", "ids": direct[:6]}
            out.say("Thanks, I can see a few paths that might connect with what you described. Which would you like to explore first?")
            return self._finish(s, out)

        # Use the whole story as evidence, but don't treat a background detail as a career decision.
        traits = self.provider.interpret_interests(s.story_text)
        if traits and s.story_turns >= 3:
            d = self._disc(s)
            d.free_text(s.story_text, traits)
            s.disc_state, s.pending, s.mode = d.to_dict(), None, "discover"
            out.say("Thanks for explaining that. I’ll use what you enjoyed as clues—not assume your past decides your future. Here are a few directions we could explore.")
            self._show_recs(s, out)
            return self._finish(s, out)

        s.pending = {"kind": "story"}
        if s.story_turns < 3:
            out.say(self.provider.story_followup(s.story_text))
        else:
            out.say("I still don't want to guess from your background alone. Can you tell me about another activity you enjoy and what part of it feels satisfying? You can also choose guided questions if you prefer.")
        return self._finish(s, out)

    def _resolve_goal(self, text):
        """Resolve explicit goal wording only. Interests and life stories belong in discovery, not guessed careers."""
        picked = []
        for seg in re.split(r"\bor\b|\band\b|,|/|;", text.lower()):
            one = self.registry.match_roles(seg)
            if len(one) == 1 and one[0] not in picked:
                picked.append(one[0])
        if len(picked) > 1:
            return picked[:6]
        exact = self.registry.match_roles(text)
        if exact:
            return exact
        return self.registry.fuzzy_roles(text)[:4]

    def _interpret(self, s, dim, text):
        """Rules first (free, instant), then the model for anything they cannot read. Returns {'value','note','clarify'}."""
        lib = self._lib(s)
        res = understand.interpret(dim, text, lib)
        if res["value"] is None and not res["clarify"]:
            d = lib.get(dim)
            got = self.provider.interpret_answer({"name": dim, "label": d.label, "question": d.question, "numeric": d.numeric, "options": d.options}, text)
            if got:
                res = {"value": got.get("value"), "note": got.get("note"), "clarify": got.get("clarify")}
        return res

    def on_choice(self, s, cid):
        out = Reply()
        kind, _, rest = cid.partition(":")
        if cid in NAV_IDS and not (cid == "more" and s.recs and not s.store.goal_role):
            s.pending = None                                   # a menu button always works, even in the middle of another flow
        if kind == "menu":
            out.say("Here's everything you can do next.")
        elif kind == "explore":
            self._start_discovery(s, out)
        elif kind == "discover":
            if rest == "continue":
                s.mode, s.pending = "discover", {"kind": "discover_chat", "stage": "interest"}
                out.say("Great. You don't need any tech experience or job titles. What are some things you enjoy doing, or find yourself noticing in everyday life? It could be planning an event, making something look good, helping someone solve a problem, fixing things, working with numbers, or something else entirely. Tell me in your own words.")
            elif rest == "cards":
                self._start_guided_discovery(s, out)
        elif kind == "disc":
            qid, i = rest.rsplit(":", 1)
            d = self._disc(s)
            p = s.pending or {}
            index = int(i)
            labels = p.get("labels") or []
            answer_label = labels[index] if 0 <= index < len(labels) else None
            try:
                d.answer(qid, index, p.get("text"), answer_label)
            except TypeError:                   # tolerate a locally mixed/older discovery.py during manual updates
                d.answer(qid, index)
            s.disc_state = d.to_dict()
            self._next_disc(s, out)
        elif kind == "more" and not rest:
            if s.recs and not s.store.goal_role:
                d = self._disc(s)
                d.keep_going = True
                s.disc_state, s.recs = d.to_dict(), None
                self._next_disc(s, out)
            else:
                out.say("Pick a step to see more ways to learn it:")
                s.pending = {"kind": "morepick"}
        elif kind == "more":
            self._more_ways(s, out, rest)
        elif kind == "rec":
            rec = s.recs[int(rest)]
            if len(rec["roles"]) == 1:
                self._set_goal(s, out, rec["roles"][0], rec["name"])
                self._advance(s, out)
            else:
                s.store.role_candidates = rec["roles"]
                s.pending = {"kind": "roles", "ids": rec["roles"]}
                out.say("One quick choice: which would you like to start with?")
        elif kind == "role":
            self._set_goal(s, out, rest, self.registry.role(rest).name)
            self._advance(s, out)
        elif kind == "ans":
            dim, i = rest.rsplit(":", 1)
            val = self._lib(s).get(dim).options[int(i)][0]
            s.store.answer(dim, val)
            s.pending = None
            if s.pathway is not None or s.mode == "planned":
                self._build(s, f"answer: {dim}")
                out.say(self._changes_text(s) or "Updated.")
                out.pathway_changed = True
            else:
                self._advance(s, out)
        elif kind == "skip":
            s.pending = None
            self._advance(s, out)
        elif kind == "cf":
            p = s.pending or {}
            s.pending = None
            if p.get("kind") == "conflict" and rest == "new":
                s.store.answer(p["dim"], p["new"], source="correction")
            if s.pathway is not None or s.mode == "planned":
                self._build(s, "conflict resolved")
                out.say(self._changes_text(s) or "Okay, noted.")
                out.pathway_changed = True
            else:
                self._advance(s, out)
        elif kind == "build":
            s.pending = None
            self._show_plan(s, out, "learner requested")
        elif kind == "plan":
            if rest == "download":
                self._download_plan(s, out)
            else:
                self._show_plan(s, out, "plan requested", rebuild=False)
        elif kind == "know":
            out.say(self._know_text(s))
        elif kind == "fix":
            s.pending = {"kind": "fixpick"}
            out.say("What would you like to correct?")
        elif kind == "fixdim":
            d = self._lib(s).get(rest)
            s.pending = {"kind": "plan", "dim": rest, "text": d.question, "options": [[v, l] for v, l in d.options]}
            out.say(d.question)
        elif kind == "sched":
            self._sched(s, out, rest)
        elif kind == "progress" and rest.startswith("rate:"):
            pending = s.pending or {}
            if pending.get("kind") != "progress_test" or not pending.get("skills") or not 0 <= pending.get("index", -1) < len(pending["skills"]):
                s.pending = None
                out.say("That skill check has expired. Start it again from My progress.")
            else:
                try:
                    level = int(rest.split(":", 1)[1])
                except (ValueError, IndexError):
                    return self._finish(s, out.say("Please choose one of the skill-level options."))
                if level not in range(4):
                    return self._finish(s, out.say("Please choose one of the skill-level options."))
                skill_id = pending["skills"][pending["index"]]
                s.store.answer(f"skill:{skill_id}", level, source="self-assessment", evidence="self_reported")
                pending["index"] += 1
                if pending["index"] < len(pending["skills"]):
                    s.pending = pending
                    self._prompt_skill_check(s, out)
                else:
                    s.pending = None
                    self._build(s, "learner self-assessment")
                    self._save_profile(s)
                    out.pathway_changed = True
                    out.say("Skill check complete. Your starting levels are self-reported estimates, not a validated exam; you can correct them anytime. I've updated your plan estimates to reflect them.")
        elif kind == "progress":
            self._progress(s, out, rest)
        elif kind == "rem":
            self._reminder_action(s, out, rest)
        elif kind == "checkin":
            self._checkin(s, out, rest)
        elif kind == "coach":
            self._coach_action(s, out, rest)
        elif kind == "community":
            self._community(s, out, rest)
        elif kind == "voice":
            s.voice_out = not s.voice_out if rest == "toggle" else rest == "on"
            out.say("Voice replies are on. I'll send a short voice note with your plan." if s.voice_out else "Voice replies are off.")
        return self._finish(s, out)

    def command(self, s, name, arg=""):
        name = name.lower().lstrip("/")
        out = Reply()
        if name in ("start", "help"):
            return self._finish(s, self.welcome(s) if not s.store.goal_role else Reply(messages=["Commands: /plan, /calendar, /community, /know, /voice on|off, /reset"]))
        if name == "reset":
            fresh = Session(s.key, s.channel, s.meta)
            s.__dict__.update(fresh.__dict__)
            self.save(s)
            return self.welcome(s)
        if name == "plan":
            return self.on_choice(s, "plan") if s.store.goal_role else self._finish(s, out.say("I don't have a goal from you yet. Tell me what you'd like to become, or say you're not sure."))
        if name in ("remind", "reminders", "calendar"):
            return self.on_choice(s, "sched:start")
        if name == "community":
            return self.on_choice(s, "community")
        if name == "know":
            return self.on_choice(s, "know")
        if name == "voice":
            return self.on_choice(s, "voice:" + ("off" if arg.strip().lower() == "off" else "on" if arg.strip().lower() == "on" else "toggle"))
        return self._finish(s, out.say("I didn't recognise that command. Try /help."))

    # ------------------------------------------------------------------ helpers for adapters (web sidebar, demos)
    def rebuild(self, s, trigger):
        out = Reply()
        self._build(s, trigger)
        out.say(self._changes_text(s))
        out.pathway_changed = True
        return self._finish(s, out)

    def change_goal(self, s, role_id):
        out = Reply()
        self._set_goal(s, out, role_id, self.registry.role(role_id).name, quiet=True)
        out.say(f"Switched your goal to {self.registry.role(role_id).name}. Your constraints and preferences carried over.")
        self._advance(s, out)
        return self._finish(s, out)

    def load_demo(self, s, role_id, values, label):
        fresh = Session(s.key, s.channel, s.meta)
        s.__dict__.update(fresh.__dict__)
        out = Reply()
        self._set_goal(s, out, role_id, "demo persona", quiet=True)
        for k, v in values.items():
            s.store.answer(k, v, source="demo persona")
        self._build(s, "demo persona")
        s.mode = "planned"
        out.say(f"Loaded {label}. Same goal, different learner. Now try the other learner and compare the plans.")
        return self._finish(s, out)

    # ------------------------------------------------------------------ goal and discovery
    def _set_goal(self, s, out, role_id, text="", quiet=False):
        s.pack = self.registry.pack_for_role(role_id)
        s.lib = Library(s.pack)
        s.store.set_goal(role_id, text, s.pack)
        for t in s.raw_texts:
            s.store.propose([u for u in self.provider.extract(t, s.lib) if s.lib.get(u.dimension)], "chat")
        s.recs, s.pathway, s.pending, s.mode = None, None, None, "planning"
        role = self.registry.role(role_id)
        if not quiet:
            out.say(f"Great, let's work towards {role.name}. {role.summary}")
            if role.advisory:
                out.say("A note before we start: " + role.advisory)

    def _start_discovery(self, s, out, initial_text=None, traits=None, awaiting_continue=False):
        """Start a conversation first; use cards only when the learner chooses them or asks for more structure."""
        s.mode, s.recs = "discover", None
        s.discovery_turns = 0
        d = self._disc(s)
        if awaiting_continue or initial_text is None:
            s.story_text = initial_text or ""
            s.pending = {"kind": "discover_chat", "stage": "permission"}
            out.say(self.provider.discovery_invitation(initial_text or ""))
        else:
            s.story_text = initial_text
            s.discovery_turns = 1
            if traits:
                d.free_text(initial_text, traits)
            s.disc_state = d.to_dict()
            s.pending = {"kind": "discover_chat", "stage": "interest"}
            out.say("Thanks for sharing that. You don't need to know any tech job titles yet. What part of that do you enjoy most, or what do you naturally find yourself doing? You can answer with another story.")
        return self._finish(s, out)

    def _continue_discovery_chat(self, s, text, out):
        """Let an unsure learner explore their own interests in plain language before role cards appear."""
        stage = (s.pending or {}).get("stage", "permission")
        normalized = re.sub(r"[^a-z']+", " ", text.lower()).strip()
        if stage == "permission" and normalized in CONTINUE_WORDS:
            s.pending = {"kind": "discover_chat", "stage": "interest"}
            out.say("Great. You don't need any tech experience or job titles. What are some things you enjoy doing, or find yourself noticing in everyday life? It could be planning an event, making something look good, helping someone solve a problem, fixing things, working with numbers, or something else entirely. Tell me in your own words.")
            return self._finish(s, out)
        if stage == "permission" and UNCERTAIN_TECH.search(text) and not STORY_CUES.search(text):
            s.story_text = (s.story_text + "\n" + text).strip()
            out.say("That's okay—you don't have to decide whether tech is for you yet. If you're open to exploring, say **continue** and we'll start with things you already enjoy outside tech.")
            return self._finish(s, out)

        direct = self.registry.match_roles(text)
        if not direct and re.search(r"\b(?:i want to be|i want to become|i'd like to be|i'd like to become|i want to work as|career as|job as|become a|become an)\b", text, re.I):
            direct = self.registry.fuzzy_roles(text)
        if len(direct) == 1:
            s.raw_texts.append(text)
            s.pending = None
            self._set_goal(s, out, direct[0], text)
            self._advance(s, out)
            return self._finish(s, out)
        if len(direct) > 1:
            s.raw_texts.append(text)
            s.store.role_candidates = direct[:6]
            s.pending = {"kind": "roles", "ids": direct[:6]}
            out.say("Thanks—those details suggest a few possible directions. Which would you like to explore first?")
            return self._finish(s, out)

        s.raw_texts.append(text)
        s.story_text = (s.story_text + "\n" + text).strip()
        s.discovery_turns += 1
        self._note_country(s, text)
        traits = self.provider.interpret_interests(text, force_model=True)
        d = self._disc(s)
        if traits:
            d.free_text(text, traits)
        s.disc_state = d.to_dict()
        if traits and s.discovery_turns >= 2:
            s.pending = None
            out.say("Thanks, that gives us something real to work with. I'll connect what you enjoy to a few possible kinds of tech work—you can tell me what feels right or wrong.")
            self._show_recs(s, out)
            return self._finish(s, out)

        s.pending = {"kind": "discover_chat", "stage": "interest"}
        if traits:
            followup = self.provider.story_followup(s.story_text)
            out.say(followup)
        elif s.discovery_turns < 3:
            out.say(self.provider.story_followup(s.story_text))
        else:
            out.say("I don't want to guess from too little information. Could you tell me about one specific thing you enjoy doing and what you like about it? You can keep describing it freely, or try a few guided prompts.")
        return self._finish(s, out)

    def _start_guided_discovery(self, s, out):
        s.mode = "discover"
        s.pending = None
        if s.story_text.strip():
            out.say("Sure. I'll carry forward what you've told me and tailor the guided prompts, rather than start the conversation over. You can skip any question or answer in your own words.")
            self._next_disc(s, out, context_bridge=True)
        else:
            out.say("Sure—we can use guided prompts about everyday activities, not technical skills. You can skip any question or answer in your own words.")
            self._next_disc(s, out)

    def _next_disc(self, s, out, context_bridge=False):
        d = self._disc(s)
        q = (CONTEXT_BRIDGE if CONTEXT_BRIDGE and context_bridge and CONTEXT_BRIDGE["id"] not in d.asked
             else d.next_question())
        s.disc_state = d.to_dict()
        if q is None:
            return self._show_recs(s, out)
        context = s.story_text.strip() or "\n".join(s.raw_texts[-6:])
        history = getattr(d, "guided_answers", [])
        try:
            card = self.provider.discovery_card(q, context, history)
            if not isinstance(card, dict):
                raise ValueError("discovery provider returned a non-object card")
        except Exception:
            logging.getLogger(__name__).exception("Contextual discovery card failed; using the safe fallback.")
            card = RulesProvider().discovery_card(q, context, history)
        labels = card.get("options")
        if (not isinstance(labels, list) or len(labels) != len(q["options"])
                or any(not isinstance(label, str) or not label.strip() for label in labels)):
            labels = [label for label, _ in q["options"]]
        question_text = card.get("text")
        if not isinstance(question_text, str) or not question_text.strip():
            question_text = q["text"]
        s.pending = {"kind": "disc", "qid": q["id"], "text": question_text, "labels": labels}
        out.say(s.pending["text"])

    def _show_recs(self, s, out):
        d = self._disc(s)
        s.pending = None
        s.recs = d.recommend(3)
        lines = ["Here is what stands out from your answers:"]
        for i, r in enumerate(s.recs, 1):
            why = " and ".join(r["reasons"]) if r["reasons"] else "a broad mix of interests"
            lines.append(f"{i}. {r['name']} ({r['fit']:.0%} fit): {r['summary']} I picked it because you seem to enjoy {why}.")
        lines.append("Pick the one that sounds most interesting, or ask me more questions if none feels right yet. You can change your mind later.")
        out.say("\n\n".join(lines))

    # ------------------------------------------------------------------ planning
    def _advance(self, s, out):
        if not s.store.goal_role:
            return
        q = next_question(s.pack, s.lib, s.store)
        if q:
            s.store.asked.append(q.dim)
            d = s.lib.get(q.dim)
            s.pending = {"kind": "plan", "dim": q.dim, "text": q.question, "options": [[v, l] for v, l in q.options]}
            out.say(self.provider.phrase(q.question) + (f"\n\n{d.why}" if d and d.why else ""))
        else:
            s.pending = None
            self._show_plan(s, out, "questions complete", intro=True)

    def _build(self, s, trigger):
        s.version += 1
        values, role = s.store.values(), s.store.goal_role
        interactions = interaction_effects(s.pack, role, values)
        accepted = [i for i in interactions if i["outcome"] == "accept"]
        st = self.agents.run(s.pack, role, values, version=s.version, interactions=accepted)
        s.prev_pathway, s.pathway = s.pathway, st["pathway"]
        s.changes, s.interactions = diff_pathways(s.prev_pathway, s.pathway), interactions
        s.live_notes, s.trace = st.get("notes", []) or [], st.get("trace", [])
        s.mode = "planned"
        self.audit.record(trigger, s.pathway, s.store.version, interactions)
        return s.pathway

    def ensure_pathway(self, s):
        if s.pathway is None and s.store.goal_role:
            self._build(s, "rebuilt from saved context")
        return s.pathway

    def _show_plan(self, s, out, trigger, rebuild=True, intro=False):
        if not s.store.goal_role:
            out.say("Tell me your goal first, or say you're not sure and I'll help you find one.")
            return
        if rebuild or s.pathway is None:
            self._build(s, trigger)
        pw = s.pathway
        if intro:
            out.say("I have enough to build your pathway. You can correct anything and I'll update it.")
        for chunk in self.pathway_messages(pw, s):
            out.say(chunk)
        out.pathway_changed = True
        out.speak = self.speak_text(pw)

    @staticmethod
    def _changes_text(s):
        return "Plan updated:\n" + "\n".join(f"- {c}" for c in s.changes) if s.changes else ""

    def pathway_messages(self, pw, s=None):
        head = [f"Your pathway: {pw.role_name}",
                f"{'Fits' if pw.feasible else 'Does not fit'} your timeframe: about {pw.weeks_needed} weeks needed, {pw.weeks_available} available, at {pw.pace_hours_per_week:.1f} h/week.",
                f"Confidence {pw.confidence:.0%}, risk level {pw.risk_level}/3."]
        sp = pw.session_plan
        head.append(f"Your rhythm: about {sp['minutes_per_day']} minutes a day in short lessons." if sp["style"] == "daily micro-sessions"
                    else f"Your rhythm: {sp['sessions_per_week']} sessions a week of about {sp['session_minutes']} minutes.")
        head += [f"- {n}" for n in sp["notes"]] + [f"- {n}" for n in (s.live_notes if s else [])]
        if pw.advisory:
            head.append("Important: " + pw.advisory)
        chunks, cur = ["\n".join(head)], ""
        for i, st in enumerate(pw.steps, 1):
            r = st.resource
            lines = [f"{i}. Weeks {st.start_week}-{st.end_week}: {st.skill_name}" + (" (beyond your timeframe)" if st.beyond_timeframe else "")]
            if r:
                lines.append(f"   {r['title']} ({r['provider']}, {r['format'].replace('_', ' ')}, {'free' if r['cost_usd'] == 0 else '$' + format(r['cost_usd'], 'g')})" + (" [found live, not reviewed]" if r.get("origin") == "live" else ""))
                if r["url"]:
                    lines.append("   " + r["url"])
                if st.study_note:
                    lines.append("   How to study: " + st.study_note)
            else:
                lines.append("   No eligible resource fits your constraints yet.")
            if st.search_links:
                lines.append("   Find videos: " + st.search_links[0]["url"])
            lines.append(f"   Done when: {st.completion_criteria}")
            block = "\n".join(lines)
            if len(cur) + len(block) > 3000:
                chunks.append(cur)
                cur = ""
            cur += ("\n\n" if cur else "") + block
        if cur:
            chunks.append(cur)
        if pw.alternatives:
            chunks.append("\n".join(pw.alternatives))
        return chunks

    def _download_plan(self, s, out):
        pw = self.ensure_pathway(s)
        if not pw:
            return out.say("Build your learning plan first, then you can download it.")
        lines = [f"# Learning plan: {pw.role_name}", "",
                 f"Estimated time: {pw.weeks_needed} weeks · {pw.pace_hours_per_week:.1f} study hours/week",
                 f"Fit: {'fits' if pw.feasible else 'needs adjustment'} · Confidence: {pw.confidence:.0%}", ""]
        for index, step in enumerate(pw.steps, 1):
            lines.extend([f"## {index}. {step.skill_name}",
                          f"Weeks {step.start_week}–{step.end_week} · about {step.hours:.1f} hours",
                          f"Complete when: {step.completion_criteria}"])
            if step.resource:
                lines.append(f"Start here: [{step.resource['title']}]({step.resource['url']})" if step.resource.get("url") else f"Start here: {step.resource['title']}")
                if step.study_note:
                    lines.append(step.study_note)
            elif step.search_links:
                lines.append(f"Browse: [{step.search_links[0]['label']}]({step.search_links[0]['url']})")
            for alt in step.alternatives[:2]:
                if alt.get("url"):
                    lines.append(f"Alternative: [{alt['title']}]({alt['url']})")
            lines.append("")
        lines.extend(["---", "Generated by DomainBridge. Resource duration and fit are estimates; check the linked source before studying."])
        out.attachments.append(Attachment("domainbridge-learning-plan.md", "\n".join(lines).encode("utf-8"), "text/markdown"))
        out.say("Your learning plan is attached as a Markdown file. You can open it in VS Code or any text editor.")

    @staticmethod
    def speak_text(pw):
        first = pw.steps[0] if pw.steps else None
        t = f"Here is your plan for {pw.role_name}. It should take about {pw.weeks_needed} weeks. "
        if first:
            t += f"You start with {first.skill_name}. " + (f"Use {first.resource['title']}. " if first.resource else "")
        return t + ("This fits your timeframe." if pw.feasible else "This does not fit your timeframe yet, so check the options I listed.")

    def _more_ways(self, s, out, step_id):
        pw = self.ensure_pathway(s)
        st = next((x for x in pw.steps if x.step_id == step_id), None)
        if not st:
            return out.say("I couldn't find that step.")
        out.say(f"More ways to learn {st.skill_name}:")
        for a in st.alternatives:
            if a.get("url"):
                out.say(f"- {a['title']} ({a['provider']}){' [live]' if a['origin'] == 'live' else ''}\n  {a['url']}")
        if st.creators:
            out.say("People worth following:\n" + "\n".join(f"- {c['name']} on {c['platform']}: {c.get('url') or c.get('handle', '')}" for c in st.creators))
        out.say("Quick explainers (short, unvetted, so use them to get the idea, then practise):\n" + "\n".join(f"- {e['label']}: {e['url']}" for e in st.explainers))
        for lk in st.search_links:
            out.say(f"{lk['label']}: {lk['url']}")
        for c in self.community.recommend(s.pack.domain_id, s.prefs.get("country"), limit=2):
            out.say(f"Ask other learners: {c['name']} ({c['platform']}) {c['url']}")

    # ------------------------------------------------------------------ helpers
    def _ack(self, s, out, applied, conflicts, explicit=False):
        lib = self._lib(s)
        if applied:
            out.say("Here's what I understood (you can correct any of it):\n" + "\n".join(f"- {lib.get(u.dimension).label}: {lib.label_for(u.dimension, u.value)}" for u in applied))
        s.store.conflicts = []
        for c in conflicts:
            lab = lambda v: lib.label_for(c["dimension"], v)
            if explicit:
                s.store.answer(c["dimension"], c["new"], source="correction")
                out.say(f"Updated {lib.get(c['dimension']).label} to {lab(c['new'])}.")
            elif not (s.pending and s.pending.get("kind") == "conflict"):
                s.pending = {"kind": "conflict", "dim": c["dimension"], "old": c["old"], "new": c["new"]}
                out.say(f"Earlier you told me {lib.get(c['dimension']).label} was {lab(c['old'])}, but now it sounds like {lab(c['new'])}. Which is right?")

    def _note_country(self, s, text):
        for code, rx in COUNTRY_WORDS.items():
            if rx.search(text):
                s.prefs["country"] = code

    def _know_text(self, s):
        lib = self._lib(s)
        if not s.store.items:
            return "I don't know much about you yet."
        lines = ["What I know about you:"]
        for dim, it in s.store.items.items():
            if lib.get(dim):
                lines.append(f"- {lib.get(dim).label}: {lib.label_for(dim, it.value)} ({it.evidence_type.replace('_', ' ')})")
        return "\n".join(lines)

    def _notify(self, member_key, reply):
        if self.notifier and member_key:
            try:
                return bool(self.notifier(member_key, reply))
            except Exception:
                return False
        return False

    # ------------------------------------------------------------------ calendar
    def _sched(self, s, out, rest):
        pw = self.ensure_pathway(s)
        if not pw:
            return out.say("Let's build your plan first, then I can add it to your calendar.")
        if rest in ("start", ""):
            s.pending = {"kind": "sched_time"}
            out.say("When in the day are you most likely to study? I'll plan your next two weeks.")
        elif rest.startswith("tod:"):
            s.prefs["time_of_day"] = rest.split(":", 1)[1]
            s.pending = None
            slots = schedule.build_slots(pw, s.prefs)
            out.attachments.append(Attachment("domainbridge-study-plan.ics", schedule.to_ics(slots), "text/calendar"))
            first = slots[0] if slots else None
            me = self.community.member(self._mk(s))
            linked = bool(me and me.get("tg_chat") and self.storage)
            if linked:
                self.storage.add_reminders(me["key"], schedule.reminders_for(slots))
            out.say(f"Done. Your next {config.SCHEDULE_DAYS_AHEAD} days are planned" + (f", starting {first.start.strftime('%A %H:%M')} for {first.minutes} minutes." if first else ".")
                    + " Download the calendar file and open it in Google, Apple or Outlook Calendar; every session has an alarm a few minutes before it starts."
                    + (" I'll also remind you on Telegram." if linked else " Want reminders on Telegram too? Sign in to the community and choose 'Get Telegram notifications'."))

    def _reminder_action(self, s, out, rest):
        action, _, rid = rest.partition(":")
        r = self.storage.get_reminder(int(rid)) if self.storage else None
        if not r or r["member_key"] != self._mk(s):
            return out.say("That reminder has expired.")
        if action == "done":
            self.storage.set_reminder(r["id"], "done")
            self.storage.log(r["member_key"], "done", {"minutes": r["minutes"]})
            n = len(self.storage.events(r["member_key"], "done"))
            out.say(f"Well done! That's {n} session{'s' if n != 1 else ''} completed. Small steps add up.")
        elif action == "snooze":
            self.storage.set_reminder(r["id"], "pending", due=time.time() + 600)
            out.say("Okay, I'll remind you again in 10 minutes.")
        else:
            self.storage.set_reminder(r["id"], "skipped")
            self.storage.log(r["member_key"], "skipped", {"minutes": r["minutes"]})
            out.say("No problem. Rest is part of learning. I'll be here for the next one.")

    # ------------------------------------------------------------------ saved plan and progress (signed-in members)
    def _save_profile(self, s):
        mk = self._mk(s)
        if not (mk and self.storage and s.store.goal_role):
            return
        s.meta.setdefault("plan_start", time.time())
        self.storage.save_profile(mk, {"goal_role": s.store.goal_role, "store": s.store.to_dict(), "prefs": s.prefs, "plan_start": s.meta["plan_start"]})

    def _restore_from_profile(self, s, mk):
        d = self.storage.load_profile(mk) if self.storage else None
        if not d or s.store.goal_role:
            return False
        s.store = ContextStore.from_dict(d["store"])
        s.prefs.update(d.get("prefs", {}))
        s.meta["plan_start"] = d.get("plan_start", time.time())
        s.pack = self.registry.pack_for_role(s.store.goal_role)
        s.lib = Library(s.pack)
        s.pending, s.recs, s.pathway = None, None, None
        self._build(s, "restored saved plan")
        return True

    def progress_data(self, s):
        mk = self._mk(s)
        pw = self.ensure_pathway(s) if s.store.goal_role else None
        if not (mk and pw and self.storage):
            return None
        return progress_mod.summarize(pw, self.storage.events(mk), self.storage.completed_skills(mk), s.meta.get("plan_start", time.time()))

    def _prompt_skill_check(self, s, out):
        pending = s.pending
        skill_id = pending["skills"][pending["index"]]
        step = next((item for item in self.ensure_pathway(s).steps if item.skill_id == skill_id), None)
        name = step.skill_name if step else skill_id.replace("_", " ")
        out.say(f"Skill check {pending['index'] + 1} of {len(pending['skills'])}: how would you rate your current ability in {name}? This is a quick self-assessment, not a scored exam.")

    def _progress(self, s, out, rest):
        if not self.ensure_pathway(s):
            return out.say("Let's build your plan first, then you can track your progress.")
        if rest == "test":
            if not self._mk(s):
                s.pending = {"kind": "progress_gate"}
                return out.say("Create a free nickname and PIN first so your skill-check estimates can be saved with your private progress.")
            pathway = self.ensure_pathway(s)
            skills = list(dict.fromkeys(step.skill_id for step in pathway.steps if step.skill_id))[:3]
            if not skills:
                return out.say("There are no skills in your current plan to check yet.")
            s.pending = {"kind": "progress_test", "skills": skills, "index": 0}
            self._prompt_skill_check(s, out)
            return
        if not self._mk(s):
            s.pending = {"kind": "progress_gate"}
            return out.say("Create a free nickname and PIN to save your plan and track your progress. You can keep your profile private.")
        p = self.progress_data(s)
        mk = self._mk(s)
        if rest.startswith("log:"):
            mins = int(rest.split(":")[1])
            cur = p["next_step"].skill_id if p["next_step"] else None
            self.storage.log(mk, "study", {"minutes": mins, "skill": cur})
            out.say(f"Logged {mins} minutes. Well done.")
        elif rest == "step" and p["next_step"]:
            self.storage.complete_skill(mk, p["next_step"].skill_id)
            out.say(f"Marked '{p['next_step'].skill_name}' as complete. Great progress!")
        out.say(progress_mod.text_summary(self.progress_data(s)))
        s.pending = {"kind": "progress_menu"}

    # ------------------------------------------------------------------ coach: weekly check-in (adapts to demonstrated behaviour)
    def _checkin(self, s, out, rest):
        pw = self.ensure_pathway(s)
        if not pw:
            return out.say("Let's build your plan first, then we can check in on it.")
        if not rest:
            s.pending = {"kind": "checkin"}
            return out.say("How did your last week of learning go?")
        s.pending = None
        pref = s.store.values().get("session_length_pref")
        if rest in ("all", "most"):
            out.say("Great work. Consistency matters more than speed. Keep going with your plan.")
            if pref == "short" and s.store.values().get("completion_history") != "finishes_short":
                s.store.answer("completion_history", "finishes_short", source="check-in", evidence="demonstrated")
        else:
            out.say("That's normal. Life gets busy, and it doesn't mean you're failing. Would you like a lighter plan? A study buddy from the community also helps many people keep going.")
            if pref == "long" and s.store.values().get("completion_history") != "drops_long":
                s.store.answer("completion_history", "drops_long", source="check-in", evidence="demonstrated")
                self._build(s, "coach: check-in evidence")
                out.say(self._changes_text(s) or "I've noted that long sessions are hard to finish and will favour shorter lessons.")
            s.pending = {"kind": "coach_offer"}

    def _coach_action(self, s, out, rest):
        s.pending = None
        if rest == "lighter":
            cur = s.store.values().get("hours_per_week", config.DEFAULTS["hours_per_week"])
            new = max(2, round(cur * 0.75))
            s.store.answer("hours_per_week", new, source="coach", evidence="demonstrated")
            self._build(s, "coach: lighter plan")
            out.say(f"Done: I've lowered your plan to about {new} hours a week. A plan you can keep is better than one you can't.")
            out.say(self._changes_text(s))
            out.pathway_changed = True
        else:
            out.say("Okay, we'll keep the plan as it is.")

    # ------------------------------------------------------------------ community
    @staticmethod
    def _mk(s):
        return s.meta.get("member")

    def secret_prompt(self, s):
        """True while the next message is a PIN: adapters must mask it on screen."""
        return bool(s.pending and s.pending.get("kind") == "pin")

    def _community(self, s, out, rest):
        domain = s.pack.domain_id if s.pack else None
        mk = self._mk(s)
        me = self.community.member(mk)
        if rest in ("", "menu"):
            if not domain:
                return out.say("Tell me your goal first and I'll point you to the right communities.")
            recs = self.community.recommend(domain, s.prefs.get("country"), limit=4)
            out.say("Communities worth joining (free):\n" + "\n".join(f"- {c['name']} ({c['platform']}): {c['description']}\n  {c['url']}" for c in recs)
                    + ("" if s.prefs.get("country") else "\nTell me which country you're in and I'll add local groups."))
            home = self.community.home_for(domain)
            if me:
                n = len(self.community.inbox(mk))
                out.say(f"You're signed in to the DomainBridge community as {me['alias']}." + (f" Home group: {home['link']}" if home["link"] else " The home group link is coming soon.")
                        + (f" You have {n} study-buddy invitation(s)." if n else ""))
            else:
                out.say(f"The DomainBridge community is for learners going the same direction as you: share progress, ask questions and find study buddies. {home['members']} member(s) so far.")
            s.pending = {"kind": "community_menu", "member": bool(me)}
        elif rest in ("join", "signin"):
            if rest == "join" and not domain:
                return out.say("Tell me your goal first, then you can join the community for it.")
            s.pending = {"kind": "alias", "mode": rest, "tries": 0}
            out.say("To join, I share only your nickname, your goal, your weekly hours and the time of day you study. Never an email or phone number. What nickname would you like? (letters and numbers only)"
                    if rest == "join" else "What is your community nickname?")
        elif rest == "cancel":
            s.pending = None
            out.say("Okay, cancelled.")
        elif rest in ("vis:yes", "vis:no"):
            if not me:
                return out.say("Please sign in first.")
            self.community.storage.update_member(mk, buddy_opt=int(rest.endswith("yes")))
            if rest.endswith("yes"):
                s.pending = {"kind": "note"}
                out.say("Optional: add a short note that study buddies will see only after you both accept (for example how to find you in the community group). Or tap Skip.")
            else:
                s.pending = None
                out.say("Okay, your profile is private. Your plan and progress are still saved when you sign in.")
        elif rest == "noteskip":
            s.pending = None
            self._joined_message(s, out)
        elif rest == "link":
            if not me:
                return out.say("Sign in to the community first, then link Telegram.")
            code = self.community.link_code(mk)
            bot = f"@{config.TELEGRAM_BOT_USERNAME}" if config.TELEGRAM_BOT_USERNAME else "the DomainBridge bot"
            out.say(f"Open Telegram, find {bot}, and send this message: /link {code}\nThe code works for {config.LINK_CODE_MINUTES} minutes. Then you'll get study-buddy invitations and session reminders there. Send /stop to the bot any time to turn it off.")
        elif rest == "unlink":
            if mk:
                self.community.unlink(mk)
            out.say("Telegram notifications are off.")
        elif rest == "signout":
            s.meta.pop("member", None)
            out.say("Signed out of the community.")
        elif rest == "leave":
            if mk:
                self.community.leave(mk)
            s.meta.pop("member", None)
            out.say("You've left the community and your profile has been deleted.")
        elif rest == "buddy":
            if not me:
                return out.say("Sign in or join the community first, then I can look for a study buddy.")
            cands = self.community.buddy_candidates(mk)
            if not cands:
                return out.say("No match yet. As more learners join, I'll be able to suggest someone. Check back soon.")
            out.say("People with a similar goal and schedule:\n" + "\n".join(f"- {self.community.describe(c)}" for c in cands))
            s.pending = {"kind": "buddy_pick", "cands": [{"key": c["key"], "alias": c["alias"]} for c in cands]}
        elif rest.startswith("invite:"):
            cand = (s.pending or {}).get("cands", [])[int(rest.split(":")[1])]
            iid = self.community.invite(mk, cand["key"])
            s.pending = None
            if iid:
                note = Reply().say(f"{me['alias']} would like to be your study buddy. {self.community.describe(me)}.")
                note.choices = [Choice(f"community:accept:{iid}", "Accept"), Choice(f"community:decline:{iid}", "Not now")]
                pushed = self._notify(cand["key"], note)
                out.say(f"Invitation sent to {cand['alias']}." + (" They've been notified on Telegram." if pushed else " They'll see it under My invitations when they next sign in."))
            else:
                out.say("You already invited them.")
        elif rest == "inbox":
            box = self.community.inbox(mk) if me else []
            if not box:
                return out.say("No study-buddy invitations right now.")
            for b in box:
                out.say(f"{self.community.describe(b['from'])} would like to be your study buddy.")
            out.choices = [c for b in box for c in (Choice(f"community:accept:{b['id']}", f"Accept {b['from']['alias']}"), Choice(f"community:decline:{b['id']}", f"Decline {b['from']['alias']}"))]
        elif rest.startswith(("accept:", "decline:")):
            act, iid = rest.split(":")
            res = self.community.respond(int(iid), act == "accept") if me else None
            if not res:
                return out.say("That invitation is no longer open.")
            inv, frm, to = res
            if act == "accept":
                note = frm.get("note") or "say hello in the community group"
                out.say(f"You and {frm['alias']} are now study buddies. How to reach them: {note}.")
                mine = to.get("note") or "say hello in the community group"
                self._notify(frm["key"], Reply().say(f"{to['alias']} accepted! You're study buddies. How to reach them: {mine}."))
            else:
                out.say("No problem.")

    def _community_text(self, s, text, out):
        p = s.pending
        if p["kind"] == "alias":
            alias = clean_alias(text)
            if not alias:
                return out.say("Please send a nickname with at least 2 letters or numbers (no symbols).")
            if p["mode"] == "join" and self.community.alias_taken(alias):
                return out.say("That nickname is already taken. Try another one, or choose Sign in if it's yours.")
            s.pending = {"kind": "pin", "mode": p["mode"], "alias": alias, "tries": p.get("tries", 0)}
            return out.say("Choose a PIN of 4 to 8 digits. You'll use it to sign in again. Don't use a PIN you use anywhere else." if p["mode"] == "join"
                           else "Enter your PIN.")
        if p["kind"] == "pin":
            pin = text.strip()
            if not (pin.isdigit() and 4 <= len(pin) <= 8):
                return out.say("The PIN must be 4 to 8 digits.")
            hours = s.store.values().get("hours_per_week")
            if p["mode"] == "join":
                m = self.community.join(p["alias"], pin, s.store.goal_role, s.prefs, hours)
                if not m:
                    s.pending = {"kind": "alias", "mode": "join", "tries": 0}
                    return out.say("That nickname was just taken. Please choose another.")
                s.meta["member"] = m["key"]
                s.pending = {"kind": "visibility"}
                return out.say(f"Welcome, {m['alias']}! Your plan and progress will now be saved. Do you want other learners to be able to find you as a study buddy? Only your nickname, goal, weekly hours and study time would be visible.")
            fails = s.meta.get("pin_fails", 0)
            m = self.community.sign_in(p["alias"], pin) if fails < 5 else None
            if m:
                s.meta["member"], s.meta["pin_fails"], s.pending = m["key"], 0, None
                restored = self._restore_from_profile(s, m["key"])
                if s.store.goal_role:
                    self.community.refresh(m["key"], s.store.goal_role, s.prefs, hours or s.store.values().get("hours_per_week"))
                out.say(f"Welcome back, {m['alias']}!" + (" I've restored your saved plan." if restored else ""))
                if restored:
                    out.pathway_changed = True
                    out.say(progress_mod.text_summary(self.progress_data(s)))
                return out
            s.meta["pin_fails"] = fails + 1
            s.pending = None
            return out.say("Too many wrong attempts. Please try again later." if fails + 1 >= 5 else "That nickname and PIN don't match. Choose Sign in to try again, or Join to create a new nickname.")
        if p["kind"] == "note":
            note = "" if text.strip().lower() == "skip" else text.strip()[:60]
            if note:
                self.community.storage.update_member(self._mk(s), note=note)
            s.pending = None
            return self._joined_message(s, out)

    def _joined_message(self, s, out):
        home = self.community.home_for(s.pack.domain_id)
        return out.say("You're in. " + (f"Join the group here: {home['link']}" if home["link"] else "The home group link will be added soon.")
                       + (f"\nAfter joining, open your topic: {home['topic_link']}" if home["topic_link"] else "")
                       + "\nYou can ask me to find a study buddy, someone with a similar goal and schedule.")

    # ------------------------------------------------------------------ choices
    def _finish(self, s, out):
        """Attach the right tappable choices for the current state."""
        lib, p = self._lib(s), s.pending or {}
        kind = p.get("kind")
        if out.choices:
            pass
        elif kind == "story":
            out.choices = [Choice("discover:cards", "Continue with guided prompts")]
        elif kind == "discover_chat":
            out.choices = ([Choice("discover:continue", "Continue")]
                           if p.get("stage") == "permission" else [])
            out.choices.append(Choice("discover:cards", "Continue with guided prompts"))
        elif kind == "plan":
            d = lib.get(p["dim"])
            out.choices = [Choice(f"ans:{p['dim']}:{i}", l) for i, (_, l) in enumerate(d.options)] + [Choice("skip", "Skip this question")]
        elif kind == "disc":
            q = question_by_id(p["qid"])
            labels = p.get("labels") or [lab for lab, _ in q["options"]]
            out.choices = [Choice(f"disc:{p['qid']}:{i}", lab) for i, lab in enumerate(labels)]
        elif kind == "conflict":
            out.choices = [Choice("cf:old", f"Keep: {lib.label_for(p['dim'], p['old'])}"[:60]), Choice("cf:new", f"Use: {lib.label_for(p['dim'], p['new'])}"[:60])]
        elif kind == "roles":
            out.choices = [Choice(f"role:{rid}", self.registry.role(rid).name) for rid in p["ids"]] + ([Choice("explore", "Help me explore")] if p.get("explore") else [])
        elif s.recs and not s.store.goal_role:
            out.choices = [Choice(f"rec:{i}", f"{r['name']} ({r['fit']:.0%} fit)") for i, r in enumerate(s.recs)] + [Choice("more", "None of these, ask me more")]
        elif kind == "sched_time":
            out.choices = [Choice("sched:tod:morning", "Morning"), Choice("sched:tod:afternoon", "Afternoon"), Choice("sched:tod:evening", "Evening"), Choice(*BACK)]
        elif kind == "progress_menu":
            out.choices = [Choice("progress:log:15", "Log 15 min"), Choice("progress:log:30", "Log 30 min"), Choice("progress:log:60", "Log 1 hour"), Choice("progress:step", "I finished this step"), Choice(*BACK)]
        elif kind == "progress_test":
            out.choices = [Choice(f"progress:rate:{level}", label) for level, label in enumerate(("Not tried yet", "I've tried it with help", "I can do basic tasks", "I can do this independently"))]
        elif kind == "progress_gate":
            out.choices = [Choice("community:join", "Create my nickname and PIN"), Choice("community:signin", "Sign in"), Choice(*BACK)]
        elif kind == "visibility":
            out.choices = [Choice("community:vis:yes", "Yes, help me find study buddies"), Choice("community:vis:no", "No, keep my profile private")]
        elif kind == "checkin":
            out.choices = [Choice("checkin:all", "I did everything"), Choice("checkin:most", "Most of it"), Choice("checkin:few", "Only a little"), Choice("checkin:none", "Nothing this week"), Choice(*BACK)]
        elif kind == "coach_offer":
            out.choices = [Choice("coach:lighter", "Yes, make it lighter"), Choice("coach:keep", "Keep my plan"), Choice("community", "Find a study buddy"), Choice(*BACK)]
        elif kind == "fixpick":
            out.choices = [Choice(f"fixdim:{d}", f"{lib.get(d).label}") for d in s.store.items if lib.get(d)][:9] + [Choice(*BACK)]
        elif kind == "morepick":
            pw = self.ensure_pathway(s)
            out.choices = [Choice(f"more:{st.step_id}", f"{i}. {st.skill_name}"[:40]) for i, st in enumerate(pw.steps, 1)][:9] + [Choice(*BACK)]
        elif kind in ("alias", "pin"):
            out.choices = [Choice("community:cancel", "Cancel")]
        elif kind == "note":
            out.choices = [Choice("community:noteskip", "Skip")]
        elif kind == "buddy_pick":
            out.choices = [Choice(f"community:invite:{i}", f"Invite {c['alias']}") for i, c in enumerate(p["cands"])] + [Choice(*BACK)]
        elif kind == "community_menu":
            linked = bool((self.community.member(self._mk(s)) or {}).get("tg_chat"))
            out.choices = ([Choice("community:buddy", "Find a study buddy"), Choice("community:inbox", "My invitations"),
                            Choice("community:unlink", "Stop Telegram notifications") if linked else Choice("community:link", "Get Telegram notifications"),
                            Choice("community:signout", "Sign out"), Choice("community:leave", "Leave community"), Choice(*BACK)]
                           if p.get("member") else [Choice("community:join", "Join the community"), Choice("community:signin", "Sign in"), Choice(*BACK)])
        elif s.channel == "telegram":
            pass                                             # the Telegram companion only sends what it was asked to
        elif s.store.goal_role and s.pathway is None and s.mode == "planning":
            out.choices = [Choice("build", "Build my plan now")]
        elif s.pathway is not None or s.mode == "planned":
            out.choices = [Choice("plan", "Show my plan"), Choice("plan:download", "Download my plan"), Choice("progress", "My progress"), Choice("sched:start", "Add to my calendar"), Choice("more", "More ways to learn"),
                           Choice("community", "Community"), Choice("checkin", "Weekly check-in"), Choice("fix", "Correct something")]
        elif not s.store.goal_role and s.mode == "start":
            out.choices = [Choice("explore", "I'm not sure yet, help me explore")]
        if s.voice_out and not out.speak and out.messages:
            out.speak = out.messages[0][:400]
        self._save_profile(s)
        self.save(s)
        return out
