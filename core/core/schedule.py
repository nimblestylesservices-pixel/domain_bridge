"""Study schedule and calendar file (.ics). Pure functions, no network.
Session sizes follow the learner's rhythm: a short-burst learner gets reminders for 5 to 20 minute bites,
a long-session learner gets fewer, longer blocks."""
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from . import config

WEEKDAY_PATTERNS = {1: [2], 2: [1, 4], 3: [0, 2, 4], 4: [0, 1, 3, 4], 5: [0, 1, 2, 3, 4], 6: [0, 1, 2, 3, 4, 5], 7: [0, 1, 2, 3, 4, 5, 6]}
WINDOW_ORDER = ["morning", "afternoon", "evening"]


def tzinfo(name):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        return timezone(timedelta(hours=1)) if name == "Africa/Lagos" else timezone.utc


@dataclass
class Slot:
    start: datetime
    minutes: int
    step_id: str
    skill: str
    title: str
    url: str
    note: str


def _times_for(count, chosen):
    t = lambda w: config.TIME_SLOTS[w][0]
    if count <= 1:
        return [t(chosen)]
    if count == 2:
        other = WINDOW_ORDER[(WINDOW_ORDER.index(chosen) + 1) % 3]
        return sorted([t(chosen), t(other)])
    if count == 3:
        return [t(w) for w in WINDOW_ORDER]
    return [t("morning"), t("afternoon"), t("late"), t("evening")]


def day_plan(session_plan):
    """-> (weekdays, sessions per day, minutes per session)"""
    if session_plan["style"] == "daily micro-sessions":
        per_day = session_plan["minutes_per_day"]
        chunks = max(1, min(config.MAX_BITES_PER_DAY, math.ceil(per_day / config.SESSION_MINUTES["short"])))
        mins = max(5, min(25, int(round(per_day / chunks / 5.0) * 5)))
        return WEEKDAY_PATTERNS[min(session_plan["days_per_week"], 7)], chunks, mins
    n = max(1, min(session_plan["sessions_per_week"], 7))
    return WEEKDAY_PATTERNS[n], 1, session_plan["session_minutes"]


def build_slots(pw, prefs, now=None, days_ahead=None):
    tz = tzinfo(prefs.get("tz", config.DEFAULT_TZ))
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    chosen = prefs.get("time_of_day") or "evening"
    weekdays, per_day, minutes = day_plan(pw.session_plan)
    steps = [s for s in pw.steps]
    idx, left = 0, steps[0].hours if steps else 0
    slots = []
    for d in range(days_ahead or config.SCHEDULE_DAYS_AHEAD):
        day = (now + timedelta(days=d)).date()
        if day.weekday() not in weekdays:
            continue
        for (h, m) in _times_for(per_day, chosen):
            start = datetime(day.year, day.month, day.day, h, m, tzinfo=tz)
            if start <= now + timedelta(minutes=config.REMINDER_LEAD_MIN):
                continue
            if idx >= len(steps):
                return slots
            st = steps[idx]
            r = st.resource or {}
            slots.append(Slot(start, minutes, st.step_id, st.skill_name, r.get("title", "choose a resource from your plan"), r.get("url") or (st.search_links[0]["url"] if st.search_links else ""), st.study_note))
            left -= minutes / 60.0
            if left <= 0 and idx + 1 < len(steps):
                idx += 1
                left = steps[idx].hours
    return slots


def reminder_text(slot):
    lines = [f"⏰ {slot.minutes} minutes now: {slot.skill}", slot.title]
    if slot.url:
        lines.append(slot.url)
    if slot.note:
        lines.append(slot.note)
    return "\n".join(lines)


def reminders_for(slots):
    """Rows for the reminders table: due a few minutes before each session starts."""
    return [{"due": (sl.start - timedelta(minutes=config.REMINDER_LEAD_MIN if sl.minutes < 30 else 10)).timestamp(), "text": reminder_text(sl), "minutes": sl.minutes} for sl in slots]


def _esc(t):
    return str(t).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line):
    raw, out = line.encode("utf-8"), []
    while len(raw) > 75:
        cut = 75
        while cut > 0 and (raw[cut] & 0xC0) == 0x80:
            cut -= 1
        out.append(raw[:cut].decode("utf-8"))
        raw = b" " + raw[cut:]
    out.append(raw.decode("utf-8"))
    return "\r\n".join(out)


def to_ics(slots, name="DomainBridge study plan"):
    """A standard calendar file: opens in Google Calendar, Apple Calendar and Outlook. No account or API needed."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    fmt = lambda dt: dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//DomainBridge//Study plan//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH", f"X-WR-CALNAME:{_esc(name)}"]
    for sl in slots:
        desc = f"{sl.title}\n{sl.url}\n{sl.note}".strip()
        lines += ["BEGIN:VEVENT", f"UID:{uuid.uuid4()}@domainbridge", f"DTSTAMP:{stamp}", f"DTSTART:{fmt(sl.start)}",
                  f"DTEND:{fmt(sl.start + timedelta(minutes=sl.minutes))}", f"SUMMARY:{_esc('Study: ' + sl.skill)}", f"DESCRIPTION:{_esc(desc)}"]
        if sl.url:
            lines.append(f"URL:{sl.url}")
        lines += ["BEGIN:VALARM", f"TRIGGER:-PT{config.REMINDER_LEAD_MIN}M", "ACTION:DISPLAY", f"DESCRIPTION:{_esc(sl.minutes)} min: {_esc(sl.skill)}", "END:VALARM", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return ("\r\n".join(_fold(l) for l in lines) + "\r\n").encode("utf-8")
