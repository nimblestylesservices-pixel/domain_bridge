"""Reusable learner-context dimensions (blueprint 5.1).

Two families: hard constraints ("reality") and soft preferences ("how this person learns").
D, C, P, I are heuristic relevance inputs (direct goal relevance, constraint relevance,
prerequisite influence, interaction potential) used by relevance screening (5.3)."""
from dataclasses import dataclass
from . import config


@dataclass
class Dim:
    name: str
    label: str
    kind: str                 # constraint | preference | skill
    question: str
    options: list             # [(value, label)] used for quick-answer buttons and validation
    effort: float
    answerability: float
    D: float
    C: float
    P: float
    I: float
    critical: bool = False
    numeric: bool = False
    why: str = ""


STATIC_DIMS = [
    Dim("hours_per_week", "Study hours per week", "constraint",
        "Let's be realistic about your week. About how many hours could you actually set aside for learning, on a normal week?",
        [(3, "About 3"), (5, "About 5"), (8, "About 8"), (12, "About 12")], 0.1, 0.95, 0.5, 1.0, 0.0, 0.9, True, True),
    Dim("timeframe_months", "Months until you want to be job-ready", "constraint",
        "When would you love to be ready to apply for jobs or start earning from this?",
        [(3, "3 months"), (6, "6 months"), (9, "9 months"), (12, "12 months")], 0.1, 0.95, 0.6, 1.0, 0.0, 0.7, True, True),
    Dim("budget", "Budget for courses", "constraint",
        "Do you have anything to spend on courses or tools, or should I stick to free options?",
        [("none", "No, free only"), ("low", "A little (about $20)"), ("medium", "Up to about $100")], 0.15, 0.9, 0.3, 1.0, 0.0, 0.6, True),
    Dim("internet", "Internet reliability", "constraint",
        "What is your internet like when you study? Steady, patchy, or hard to come by?",
        [("reliable", "Reliable"), ("unreliable", "Unreliable or expensive"), ("offline_mostly", "Mostly offline")], 0.1, 0.9, 0.2, 0.9, 0.0, 0.8),
    Dim("device", "Main device", "constraint",
        "What will you mostly be learning on: a phone, an older laptop, or something stronger?",
        [("phone_only", "Phone only"), ("old_laptop", "Phone + older laptop"), ("good_laptop", "Good laptop")], 0.1, 0.95, 0.3, 0.9, 0.0, 0.7),
    Dim("electricity", "Electricity", "constraint",
        "And the power supply: does it cut out often when you would be studying?",
        [("stable", "Stable"), ("unstable", "Frequent outages")], 0.1, 0.9, 0.1, 0.7, 0.0, 0.5),
    Dim("session_length_pref", "Preferred session length", "preference",
        "Think about how you learn best. Do you do better with short bursts, a bit every day, or with long focused sittings?",
        [("short", "Short (5-15 min)"), ("medium", "Medium (30-45 min)"), ("long", "Long (1 hour+)")], 0.15, 0.85, 0.5, 0.2, 0.0, 0.8),
    Dim("format_pref", "Preferred format", "preference",
        "When you learn something new, what do you enjoy most: short videos, trying things yourself, reading, long courses, or building a project?",
        [("short_video", "Short videos"), ("interactive", "Hands-on exercises"), ("reading", "Reading"), ("long_course", "Long video courses"), ("project", "Building projects")],
        0.2, 0.8, 0.4, 0.2, 0.0, 0.6),
    Dim("completion_history", "What you usually finish", "preference",
        "Think of the last course you started. Which sounds more like you?",
        [("finishes_short", "I finish short lessons"), ("drops_long", "I drop long courses"), ("finishes_long", "I finish long courses")],
        0.2, 0.7, 0.3, 0.1, 0.0, 0.7),
    Dim("learning_approach", "How you like to learn a new idea", "preference",
        "When you meet a new idea, do you like to understand the concept first, or jump in and try it?",
        [("concept_first", "Understand it first"), ("practice_first", "Try it first"), ("mixed", "A bit of both")], 0.2, 0.8, 0.4, 0.1, 0.0, 0.7),
    Dim("motivation_style", "What keeps you going", "preference",
        "What usually keeps you going when motivation dips?",
        [("streaks", "Daily streaks"), ("visible_progress", "Seeing progress"), ("deadlines", "Deadlines"), ("accountability", "Someone checking in")],
        0.2, 0.8, 0.2, 0.1, 0.0, 0.2),
]

SKILL_LEVEL_OPTIONS = [(0, "Never used it"), (1, "A little (beginner)"), (2, "Comfortable")]


def skill_dims(pack):
    dims = []
    dependents = {}
    for s in pack.skills.values():
        for pre in s.prerequisites:
            dependents[pre["skill"]] = dependents.get(pre["skill"], 0) + 1
    for s in pack.skills.values():
        if not s.askable:
            continue
        P = 0.7 if dependents.get(s.skill_id) else 0.4
        dims.append(Dim(f"skill:{s.skill_id}", f"Current level: {s.name}", "skill",
                        f"How would you describe your experience with {s.question_label or s.name}? Be honest, there is no wrong answer.",
                        SKILL_LEVEL_OPTIONS, 0.15, 0.85, 0.9, 0.2, P, 0.3,
                        why="This lets me skip what you already know and start at the right level."))
    return dims


class Library:
    def __init__(self, pack):
        self.dims = {d.name: d for d in STATIC_DIMS + (skill_dims(pack) if pack else [])}

    def get(self, name):
        return self.dims.get(name)

    def label_for(self, name, value):
        d = self.get(name)
        if not d:
            return str(value)
        for v, lab in d.options:
            if v == value:
                return lab
        return str(value)

    def valid(self, name, value):
        d = self.get(name)
        if not d:
            return False
        if d.numeric:
            try:
                v = float(value)
            except (TypeError, ValueError):
                return False
            return (0 < v <= 80) if name == "hours_per_week" else (0 < v <= 36)
        return value in [v for v, _ in d.options]

    def relevance(self, name):
        d = self.get(name)
        w = config.REL_WEIGHTS
        r = w[0] * d.D + w[1] * d.C + w[2] * d.P + w[3] * d.I
        if d.critical:
            return r, "retain"       # critical constraints bypass ordinary cut-offs
        if r >= config.REL_RETAIN:
            return r, "retain"
        if r >= config.REL_DEFER:
            return r, "defer"
        return r, "exclude"


WHY = {
    "hours_per_week": "Your hours decide how many skills fit in your timeframe.",
    "timeframe_months": "Your deadline decides what is realistic and what comes after.",
    "budget": "This decides whether I can include paid courses at all.",
    "internet": "This decides whether I choose streaming videos or downloadable lessons.",
    "device": "Some tools only run on a laptop, so this decides which lessons are possible for you.",
    "electricity": "This helps me plan sessions that survive power cuts.",
    "session_length_pref": "People finish what fits their rhythm, so this shapes how I cut the plan into sessions.",
    "format_pref": "I would rather give you lessons in a format you will actually enjoy.",
    "completion_history": "What you have actually finished before is the best clue to what you will finish next.",
    "learning_approach": "This decides whether each step starts with an explainer or with an exercise.",
    "motivation_style": "This helps with how the plan keeps you going.",
}
for _d in STATIC_DIMS:
    _d.why = WHY.get(_d.name, "")
