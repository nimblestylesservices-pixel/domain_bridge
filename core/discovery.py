"""Goal discovery for learners who do not know what they want yet.

Warm, open questions build an interest profile over six traits. Each role has a trait profile
(in its domain pack). Fit = cosine similarity between the learner profile and the role profile.
The next question is the one whose answers would separate the current top roles the most
(same idea as decision impact in questions.py). The stopping rule fires when the leader is clear.
Scoring is deterministic and testable; an LLM may only rephrase questions and read free text."""
import math
import re
from . import config

TRAITS = {
    "visual": "making things look and feel good",
    "logic": "solving puzzles and building logic",
    "security": "finding weak spots and protecting systems",
    "data": "digging into numbers and patterns",
    "empathy": "understanding people and what they need",
    "interactive": "building things people can click and use",
}

CONTEXT_BRIDGE = dict(
    id="context_bridge",
    text="Thinking about what you just shared, which part of that activity would you most enjoy doing more of?",
    options=[
        ("Choosing the words, look, style or small details", dict(visual=1, empathy=.5)),
        ("Planning the steps and figuring out how to make it work", dict(logic=1.5)),
        ("Checking that important details are accurate, safe and reliable", dict(security=1, data=.5, logic=.5)),
        ("Keeping track of what works and noticing patterns", dict(data=1.5, logic=.5)),
        ("Talking with people and understanding what matters to them", dict(empathy=1.5)),
        ("Making something people can read, watch, use or interact with", dict(interactive=1, visual=.5, empathy=.5)),
    ],
)

QUESTIONS = [
    dict(id="afternoon", text="Imagine a free afternoon with a laptop and no pressure. Which of these would you actually enjoy most?",
         options=[("Making something look beautiful, like a poster, a logo or an app screen", dict(visual=2, empathy=.5)),
                  ("Working out why something is broken and fixing it", dict(logic=2, security=.5)),
                  ("Digging through numbers to find a pattern nobody noticed", dict(data=2, logic=.5)),
                  ("Building a small website or app that people can click and use", dict(interactive=2, logic=1, visual=.5)),
                  ("Trying to find the weak spot in a system, in a legal practice lab", dict(security=2, logic=1))]),
    dict(id="annoying_app", text="When an app or website annoys you, what goes through your mind?",
         options=[("\"I could design this so much better\"", dict(empathy=1.5, visual=1, interactive=.5)),
                  ("\"I wonder how this is built and how I'd code it\"", dict(logic=1.5, interactive=1)),
                  ("\"Is my data actually safe here?\"", dict(security=1.5)),
                  ("I just move on", dict())]),
    dict(id="problem_type", text="Which kind of problem sounds more fun to you?",
         options=[("A puzzle that has one right answer", dict(logic=1.5, security=.5)),
                  ("An open question where I have to talk to people to find out what they need", dict(empathy=1.5, data=.5)),
                  ("A messy pile of information that needs making sense of", dict(data=1.5)),
                  ("Making something look and feel exactly right", dict(visual=1.5))]),
    dict(id="coding_hours", text="Be honest: how do you feel about writing code for hours at a time?",
         options=[("I'd love it", dict(logic=1.5, interactive=.5)),
                  ("Fine, as long as I can see results on screen", dict(interactive=1.5, logic=.5, visual=.5)),
                  ("I'd rather not code much", dict(visual=1, empathy=1, logic=-1)),
                  ("I don't know yet", dict())]),
    dict(id="headline", text="Which headline would you click on first?",
         options=[("How a hacker got in, and how the team caught them", dict(security=2)),
                  ("Why this redesign doubled sign-ups", dict(empathy=1, visual=1, interactive=.5, data=.5)),
                  ("The numbers that predicted what nobody saw coming", dict(data=1.5)),
                  ("How this app handles a million users at once", dict(logic=1.5))]),
    dict(id="reward", text="Which result would feel most rewarding to you?",
         options=[("A page or app that is live and people are using it", dict(interactive=1.5)),
                  ("A chart that changes an important decision", dict(data=1.5)),
                  ("A design that makes people say \"wow\"", dict(visual=1.5)),
                  ("A system that stays safe and stable", dict(security=1, logic=1)),
                  ("Someone telling me \"this finally made sense to me\"", dict(empathy=1.5))]),
    dict(id="people", text="Do you recharge more around people or in deep, quiet focus?",
         options=[("Around people, talking and listening", dict(empathy=1.5)),
                  ("Deep focus on my own", dict(logic=1, security=.5, data=.5)),
                  ("A bit of both", dict())]),
]

KEYWORDS = {
    "visual": ["design", "logo", "poster", "brand", "figma", "creative", "art", "drawing", "colour", "color", "beautiful", "illustrat", "display", "arrange items", "presentation", "photography", "photo", "fashion", "styling", "interior", "decor", "decoration", "makeup", "craft", "animation", "video editing", "visual content", "graphics", "layout", "thumbnail", "aesthetic"],
    "logic": ["code", "coding", "program", "backend", "api", "server", "python", "algorithm", "puzzle", "debug", "organize", "organise", "planning", "stock", "inventory", "repair", "fixing", "troubleshoot", "workflow", "process", "logistics", "scheduling", "strategy", "problem solving", "operations", "cooking", "baking", "recipes", "gardening", "planting", "farming", "sports strategy", "playing chess", "board games", "travel planning"],
    "security": ["hack", "security", "cyber", "protect", "protecting", "attack", "defend", "malware", "privacy", "safe", "safety", "fraud", "risk", "reliable", "keep information private"],
    "data": ["data", "dashboard", "analysis", "analytics", "excel", "numbers", "statistics", "chart", "insight", "sales figures", "track sales", "tracking sales", "compare sales", "comparing sales", "records", "pricing", "metrics", "engagement", "performance", "conversions", "seo", "reporting", "measure results", "track results", "tracking results", "patterns", "survey results", "customer feedback", "budgeting", "forecast", "sports scores", "track scores", "fitness tracking", "crop yield", "recipe measurements"],
    "empathy": ["people", "users", "user", "research", "help others", "understand", "communicat", "teach", "customer", "clients", "selling", "persuad", "negotiat", "copywriting", "copywriter", "copy writing", "content writing", "content writer", "content creation", "content creator", "write", "writing", "writer", "blog", "blogging", "storytelling", "stories", "captions", "newsletter", "proofread", "script writing", "audience", "social media", "community", "event planning", "organize events", "organise events", "counseling", "counselling", "mentor", "coach", "explain", "presenting", "interviews", "listening", "customer support", "teaching", "public speaking", "planning a community event", "volunteering", "community work", "caregiving", "music", "singing", "songwriting", "dancing", "acting", "performing", "hosting", "coaching a team"],
    "interactive": ["website", "web", "app", "frontend", "front end", "react", "build things", "mobile", "interactive", "publish", "publishing", "podcast", "create videos", "make videos", "create content", "make content", "content creation", "content creator", "social media posts", "digital experience", "video production", "filmmaking", "gaming", "video games", "streaming", "live streaming"],
}


def interpret_text(text):
    """Keyword fallback: free text -> trait deltas (+1 per trait mentioned, capped at 2)."""
    t = text.lower()
    out = {}
    for trait, kws in KEYWORDS.items():
        hits = sum(1 for k in kws if re.search(r"(?<![a-z])" + re.escape(k), t))
        if hits:
            out[trait] = min(2.0, float(hits))
    return out


def _cos(a, b):
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


class Discovery:
    def __init__(self, registry):
        self.registry = registry
        self.profile = {t: 0.0 for t in TRAITS}
        self.asked = []
        self.pending = None
        self.keep_going = False        # learner asked for more questions
        self.guided_answers = []

    def to_dict(self):
        return {"profile": self.profile, "asked": self.asked, "pending": self.pending, "keep_going": self.keep_going,
                "guided_answers": self.guided_answers}

    def load(self, d):
        self.profile.update(d.get("profile", {}))
        self.asked, self.pending, self.keep_going = d.get("asked", []), d.get("pending"), d.get("keep_going", False)
        self.guided_answers = d.get("guided_answers", [])
        return self

    # -- state ---------------------------------------------------------------
    def _vec(self, extra=None):
        p = dict(self.profile)
        for t, v in (extra or {}).items():
            p[t] = p.get(t, 0) + v
        return [max(p[t], 0.0) + config.DISC_PRIOR for t in TRAITS]

    def apply(self, deltas):
        for t, v in deltas.items():
            if t in self.profile:
                self.profile[t] += float(v)

    def answer(self, qid, option_index, question_text=None, answer_label=None):
        q = question_by_id(qid)
        label, deltas = q["options"][option_index]
        self.apply(deltas)
        if qid not in self.asked:
            self.asked.append(qid)
        self.guided_answers.append({"question": question_text or q["text"], "answer": answer_label or label})
        self.pending = None

    def free_text(self, text, extra_deltas=None):
        self.apply(extra_deltas if extra_deltas is not None else interpret_text(text))

    # -- scoring -------------------------------------------------------------
    def role_fits(self, extra=None):
        v = self._vec(extra)
        out = []
        for role in self.registry.all_roles():
            rv = [role.traits.get(t, 0.0) for t in TRAITS]
            out.append((role.role_id, _cos(v, rv)))
        return sorted(out, key=lambda x: -x[1])

    def families(self, extra=None):
        """Best role per family (python and node backend collapse into one 'Backend developer')."""
        seen, out = set(), []
        for rid, fit in self.role_fits(extra):
            fam = self.registry.role(rid).family or rid
            if fam not in seen:
                seen.add(fam)
                out.append((fam, rid, fit))
        return out

    def margin(self):
        f = self.families()
        return f[0][2] - f[1][2] if len(f) > 1 else 1.0

    def ready(self):
        n = len(self.asked)
        if self.keep_going:
            return n >= len(QUESTIONS)
        if n >= config.DISC_MAX_QUESTIONS:
            return True
        return n >= config.DISC_MIN_QUESTIONS and self.margin() >= config.DISC_MARGIN

    # -- question choice -----------------------------------------------------
    def next_question(self):
        remaining = [q for q in QUESTIONS if q["id"] not in self.asked]
        if not remaining or self.ready():
            return None
        top = [fam for fam, _, _ in self.families()[:4]]

        def spread(q):
            vecs = []
            for _, deltas in q["options"]:
                fits = {fam: fit for fam, _, fit in self.families(deltas)}
                vecs.append([fits[f] for f in top])
            pairs = [(a, b) for i, a in enumerate(vecs) for b in vecs[i + 1:]]
            return sum(sum(abs(x - y) for x, y in zip(a, b)) for a, b in pairs) / len(pairs) if pairs else 0.0
        q = max(remaining, key=spread)
        self.pending = q["id"]
        return q

    # -- result --------------------------------------------------------------
    def recommend(self, k=3):
        norm = math.sqrt(sum(self.profile[t] ** 2 for t in TRAITS)) or 1.0
        out = []
        for fam, rid, fit in self.families()[:k]:
            role = self.registry.role(rid)
            contrib = sorted(((self.profile[t] / norm) * role.traits.get(t, 0), t) for t in TRAITS)
            reasons = [TRAITS[t] for c, t in reversed(contrib) if c > 0.05][:2]
            out.append(dict(family=fam, role_id=rid, name=role.family_label or role.name, summary=role.summary, fit=fit,
                            reasons=reasons, roles=[r.role_id for r in self.registry.all_roles() if (r.family or r.role_id) == fam]))
        return out


def question_by_id(qid):
    if qid == CONTEXT_BRIDGE["id"]:
        return CONTEXT_BRIDGE
    return next(q for q in QUESTIONS if q["id"] == qid)
