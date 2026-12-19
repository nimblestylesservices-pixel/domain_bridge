"""Everyday-language understanding for answers, with no model needed. The model (when available) handles whatever these rules cannot.
Converts phrases like "5 days, 2 hours a day" or "the whole 5 days" into the numbers the planner needs, and tells the learner what it understood."""
import math
import re

WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
NUM = r"(\d+(?:\.\d+)?|" + "|".join(WORDS) + r")"
DAYNUM = r"(\d+|one|two|three|four|five|six|seven)"
PERDAY = r"(?:(?:a|per|each|every|/)\s*day|daily)"
WHOLE_DAY_HOURS = 4            # "the whole day" is planned as 4 focused hours, and the learner is told so
MAX_WEEKLY_HOURS = 60


def _n(tok):
    tok = tok.lower()
    return float(tok) if re.fullmatch(r"\d+(?:\.\d+)?", tok) else float(WORDS[tok])


def _fmt(x):
    return f"{x:g}"


def parse_hours(text, assume=True):
    """-> (hours_per_week | None, note | None, clarify | None)"""
    t = text.lower().replace("-", " ")
    days = None
    if re.search(r"week ?days|monday (?:to|through) friday|mon[- ]fri", t):
        days = 5
    if re.search(r"week ?ends?", t) and not re.search(r"week ?days", t):
        days = 2
    if re.search(r"every ?day|daily|all week|7 days|seven days|whole week", t):
        days = 7
    m = re.search(r"\b" + DAYNUM + r"\s*days?\b", t)
    if m and days is None:
        days = int(min(_n(m.group(1)), 7))
    # explicit weekly total
    m = re.search(NUM + r"\s*(?:hours?|hrs?|h)\b\s*(?:a|per|each|every|/)\s*week", t)
    if m:
        return min(_n(m.group(1)), MAX_WEEKLY_HOURS), None, None
    # per-day hours
    hpd = None
    m = re.search(NUM + r"\s*(?:hours?|hrs?|h)\b\s*" + PERDAY, t)
    if m:
        hpd = _n(m.group(1))
    elif re.search(r"half an? hour " + PERDAY, t):
        hpd = 0.5
    else:
        m = re.search(NUM + r"\s*(?:minutes?|mins?)\s*" + PERDAY, t)
        if m:
            hpd = _n(m.group(1)) / 60
    if hpd is not None:
        d = days or 5
        total = min(hpd * d, MAX_WEEKLY_HOURS)
        return total, f"{_fmt(hpd)} hour{'s' if hpd != 1 else ''} a day on {d} days is about {_fmt(round(total, 1))} hours a week", None
    if days and re.search(r"whole|all day|full ?time|entire|free all|every hour", t):
        if assume:
            total = WHOLE_DAY_HOURS * days
            return total, f"you're free on {days} days, so I'll plan about {WHOLE_DAY_HOURS} focused hours a day, about {total} hours a week. Tell me if that's too much or too little", None
    if days:
        return None, None, f"Thanks, {days} days a week. About how many hours can you study on each of those days?"
    m = re.fullmatch(r"\s*" + NUM + r"\s*(?:hours?|hrs?|h)?\s*", t)
    if m:
        return min(_n(m.group(1)), MAX_WEEKLY_HOURS), None, None
    m = re.search(NUM + r"\s*(?:hours?|hrs?)\b", t)
    if m and "day" not in t:
        return min(_n(m.group(1)), MAX_WEEKLY_HOURS), None, None
    return None, None, None


def parse_months(text):
    """-> (months | None, note | None)"""
    t = text.lower()
    m = re.search(NUM + r"\s*(?:months?|mos?)\b", t)
    if m:
        return int(round(_n(m.group(1)))), None
    m = re.search(NUM + r"\s*weeks?\b", t)
    if m:
        w = _n(m.group(1))
        return max(1, math.ceil(w / 4.33)), f"{_fmt(w)} weeks is about {max(1, math.ceil(w / 4.33))} month(s)"
    m = re.search(NUM + r"\s*years?\b", t) or re.search(r"\b(?:a|one|1|next) year\b|within a year|by next year", t)
    if m:
        try:
            y = _n(m.group(1))
        except (IndexError, KeyError, ValueError):
            y = 1.0
        return int(min(36, round(y * 12))), None
    if re.fullmatch(r"\s*\d+\s*", t):
        return int(t), None
    if re.search(r"asap|as soon as|quickly|fast", t):
        return 3, "as soon as possible, so I'll plan for 3 months"
    return None, None


SKILL_LEVEL_RULES = [(0, r"never|none|no experience|zero|nothing|haven'?t|not at all|brand new|total beginner|know nothing"),
                     (2, r"comfortable|confident|proficient|advanced|experienced|good at|strong|use it (?:daily|at work)"),
                     (1, r"little|beginner|basic|some|started|learning|bit|familiar")]


def interpret_option(dim, text, library):
    """Map free text to one option value of a question, or None."""
    from .llm import extract_rules
    t = text.lower()
    for u in extract_rules(text):
        if u.dimension == dim and library.valid(dim, u.value):
            return u.value
    d = library.get(dim)
    if dim.startswith("skill:"):
        for level, rx in SKILL_LEVEL_RULES:
            if re.search(rx, t):
                return level
    for val, label in d.options:
        words = [w for w in re.findall(r"[a-z]+", label.lower()) if len(w) > 3]
        if words and any(w in t for w in words):
            return val
    return None


def interpret(dim, text, library):
    """-> {'value', 'note', 'clarify'} using rules only."""
    if dim == "hours_per_week":
        v, note, clar = parse_hours(text)
        return {"value": v, "note": note, "clarify": clar}
    if dim == "timeframe_months":
        v, note = parse_months(text)
        return {"value": v, "note": note, "clarify": None}
    d = library.get(dim)
    if d and d.numeric:
        m = re.search(r"\d+(?:\.\d+)?", text)
        return {"value": (float(m.group(0)) if m else None), "note": None, "clarify": None}
    return {"value": interpret_option(dim, text, library), "note": None, "clarify": None}
