"""Progress monitoring. Credits logged study time to the plan's steps in order, honours steps marked complete,
and reports percent done, streak, this week's minutes and whether the learner is ahead, on track or behind.
Pure functions over the plan and the event log, so they are easy to test and to explain."""
import json
import time
from datetime import datetime, timedelta, timezone


def _day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).date()


def summarize(pw, events, completed, plan_start, now=None):
    now = now or time.time()
    logs = []
    for e in events:
        if e["kind"] in ("study", "done"):
            try:
                logs.append((e["ts"], float(json.loads(e["payload"]).get("minutes", 0))))
            except (ValueError, TypeError):
                pass
    logged_h = sum(m for _, m in logs) / 60.0
    remaining, steps, credited = logged_h, [], 0.0
    for st in pw.steps:
        if st.skill_id in completed:
            steps.append({"step": st, "logged": st.hours, "pct": 1.0, "status": "done"})
            credited += st.hours
            continue
        take = min(remaining, st.hours)
        remaining -= take
        credited += take
        pct = take / st.hours if st.hours else 1.0
        steps.append({"step": st, "logged": take, "pct": pct, "status": "done" if pct >= 0.999 else "in progress" if take > 0 else "not started"})
    needed = sum(st.hours for st in pw.steps) or 1.0
    nxt = next((x["step"] for x in steps if x["status"] != "done"), None)
    days = sorted({_day(ts) for ts, _ in logs}, reverse=True)
    today, streak, cursor = _day(now), 0, None
    if days and days[0] >= today - timedelta(days=1):
        cursor = days[0]
        for d in days:
            if d == cursor:
                streak += 1
                cursor -= timedelta(days=1)
            else:
                break
    week_min = sum(m for ts, m in logs if now - ts <= 7 * 86400)
    target_min = pw.pace_hours_per_week * 60
    weeks_elapsed = max(0.0, (now - plan_start) / (7 * 86400))
    expected = min(needed, weeks_elapsed * pw.pace_hours_per_week)
    if expected < 0.5:
        status = "just started"
    else:
        r = credited / expected
        status = "ahead of plan" if r >= 1.15 else "on track" if r >= 0.85 else "behind plan"
    return {"percent": credited / needed, "hours_logged": logged_h, "hours_needed": needed, "steps": steps, "next_step": nxt, "streak": streak,
            "week_minutes": round(week_min), "week_target": round(target_min), "status": status, "weeks_elapsed": weeks_elapsed,
            "expected_hours": expected, "sessions_logged": len(logs), "hours_credited": credited}


def text_summary(p):
    lines = [f"Progress: {p['percent']:.0%} of your plan ({p['hours_credited']:.1f} of {p['hours_needed']:.0f} hours credited), {p['status']}.",
             f"This week: {p['week_minutes']} of about {p['week_target']} minutes. Study streak: {p['streak']} day{'s' if p['streak'] != 1 else ''}."]
    if p["next_step"]:
        lines.append(f"Next up: {p['next_step'].skill_name}.")
    else:
        lines.append("You've completed every step in your plan. Time to build your portfolio and apply!")
    return "\n".join(lines)
