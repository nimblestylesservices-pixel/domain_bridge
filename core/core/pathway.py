"""Pathway service: skill gaps -> prerequisite closure -> feasible ordered plan -> explanation.
Also: risk screening (blueprint 8), context interactions (6) and pathway diffing."""
import heapq
import math
from . import config
from .decision import effective_ctx, rank_resources
from .schemas import Pathway, PathwayStep

IMPORTANCE_RANK = {"core": 0, "prerequisite": 0, "recommended": 1}
IMPORTANCE_WEIGHT = {"core": 1.0, "prerequisite": 1.0, "recommended": 0.4}


def _hours(skill, a, b):
    h = skill.hours_by_level
    return float(h[b] - h[a])


def _closure(pack, role, ctx, only=None):
    """Needed skills incl. prerequisites: {skill_id: [from, to, importance]}."""
    cur = lambda s: int(ctx.get(f"skill:{s}", 0))
    need = {}
    for req in role.requirements:
        if only and req["skill_id"] not in only:
            continue
        s = req["skill_id"]
        if cur(s) < req["target_level"]:
            need[s] = [cur(s), req["target_level"], req["importance"]]
    changed = True
    while changed:
        changed = False
        for sid in list(need):
            for pre in pack.skills[sid].prerequisites:
                p, minlvl = pre["skill"], pre["min_level"]
                if cur(p) >= minlvl:
                    continue
                if p not in need:
                    need[p] = [cur(p), minlvl, "prerequisite"]
                    changed = True
                elif need[p][1] < minlvl:
                    need[p][1] = minlvl
                    changed = True
    return need


def _topo_order(pack, need):
    indeg = {s: 0 for s in need}
    out = {s: [] for s in need}
    for s in need:
        for pre in pack.skills[s].prerequisites:
            if pre["skill"] in need:
                indeg[s] += 1
                out[pre["skill"]].append(s)
    key = lambda s: (IMPORTANCE_RANK[need[s][2]], pack.skills[s].order)
    heap = [(key(s), s) for s, d in indeg.items() if d == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        _, s = heapq.heappop(heap)
        order.append(s)
        for n in out[s]:
            indeg[n] -= 1
            if indeg[n] == 0:
                heapq.heappush(heap, (key(n), n))
    return order


def _session_plan(ctx, steps, pace_hours):
    pref = ctx.get("session_length_pref")
    minutes_week = pace_hours * 60
    notes = []
    if ctx["internet"] != "reliable":
        notes.append("Download videos and notebooks whenever you have a connection; study offline the rest of the time.")
    if ctx["electricity"] == "unstable":
        notes.append("Keep sessions short and save work often; do laptop-only practice when power is on and phone-friendly lessons when it is off.")
    if pref == "short":
        per_day = minutes_week / config.STUDY_DAYS_PER_WEEK
        return {"style": "daily micro-sessions", "days_per_week": config.STUDY_DAYS_PER_WEEK,
                "minutes_per_day": round(per_day), "session_minutes": config.SESSION_MINUTES["short"], "notes": notes}
    length = config.SESSION_MINUTES["long" if pref == "long" else "medium"]
    raw = minutes_week / length
    sessions = max(1, math.floor(raw) if pref == "long" else round(raw))
    minutes = int(round(minutes_week / sessions / 5.0) * 5)
    return {"style": "focused sessions" if pref == "long" else "steady sessions", "sessions_per_week": sessions,
            "session_minutes": minutes, "notes": notes}


def _approach_note(ctx, res):
    a = ctx.get("learning_approach")
    if not res:
        return ""
    if a == "concept_first":
        return " Start with a short explainer to get the idea, then practise."
    if a == "practice_first":
        return " Start with the exercise, and look up the idea only when you get stuck."
    return ""


def _study_note(plan, res):
    if res is None:
        return ""
    if plan["style"] == "daily micro-sessions":
        unit = min(res["unit_minutes"], config.SESSION_MINUTES["short"] if res["chunkable"] else res["unit_minutes"])
        per_day = max(1, min(config.MAX_LESSONS_PER_DAY, round(plan["minutes_per_day"] / max(unit, 1))))
        return f"About {per_day} short lesson{'s' if per_day != 1 else ''} a day ({unit} min each), {plan['days_per_week']} days a week."
    return f"{plan['sessions_per_week']} session{'s' if plan['sessions_per_week'] != 1 else ''} a week of about {plan['session_minutes']} minutes."


def build_pathway(pack, role_id, values, version=1, interactions=None, extras=None, banned=None):
    role = pack.roles[role_id]
    ctx, assumptions = effective_ctx(values)
    if ctx.get("session_length_pref") is None:
        assumptions.append("no session-length preference known, so a steady medium rhythm is planned and format fit is not used in ranking")
    cur = lambda s: int(ctx.get(f"skill:{s}", 0))
    for req in role.requirements:
        if f"skill:{req['skill_id']}" not in values and pack.skills[req["skill_id"]].askable:
            assumptions.append(f"{pack.skills[req['skill_id']].name} level unknown, assumed beginner (0)")

    pace = ctx["hours_per_week"] * config.UTILISATION
    weeks_avail = max(1, round(ctx["timeframe_months"] * config.WEEKS_PER_MONTH))
    usable = pace * weeks_avail

    need = _closure(pack, role, ctx)
    core_need = {s: v for s, v in need.items() if v[2] != "recommended"}
    # keep recommended skills only if the core plan leaves room (a recommended skill brings its prerequisites)
    included = dict(core_need)
    deferred_rec = []
    hours_so_far = sum(_hours(pack.skills[s], v[0], v[1]) for s, v in included.items())
    for req in role.requirements:
        if req["importance"] != "recommended" or req["skill_id"] not in need:
            continue
        add = _closure(pack, role, ctx, only={req["skill_id"]})
        add = {s: v for s, v in add.items() if s not in included}
        add_h = sum(_hours(pack.skills[s], v[0], v[1]) for s, v in add.items())
        if hours_so_far + add_h <= usable:
            included.update(add)
            hours_so_far += add_h
        else:
            deferred_rec.append(pack.skills[req["skill_id"]].name)

    order = _topo_order(pack, included)
    plan_style = _session_plan(ctx, [], pace)
    steps, cum, excluded_all = [], 0.0, []
    for i, sid in enumerate(order, 1):
        skill = pack.skills[sid]
        frm, to, imp = included[sid]
        hrs = _hours(skill, frm, to)
        rows, excluded = rank_resources(pack, sid, ctx, extras, banned)
        best = rows[0] if rows else None
        reqs = [r for r in role.requirements if r["skill_id"] == sid]
        facts = pack.facts_for_requirement(reqs[0]) if reqs else []
        n_ind, pending = pack.support(facts)
        step = PathwayStep(step_id=f"s{i}", skill_id=sid, skill_name=skill.name, importance=imp, from_level=frm, to_level=to,
                           hours=hrs, resource=None, alternatives=[], completion_criteria=skill.completion_criteria,
                           excluded=excluded, independent_sources=n_ind, pending_sources=pending)
        start_h, end_h = cum, cum + hrs
        step.start_week = int(start_h // pace) + 1 if pace else 1
        step.end_week = max(step.start_week, math.ceil(end_h / pace)) if pace else 1
        step.beyond_timeframe = step.end_week > weeks_avail
        cum = end_h
        step.search_links = search_links(skill, ctx)
        step.explainers = explainer_links(skill)
        step.creators = pack.creators.get(sid, [])
        step.reasons.append(f"You are at level {frm} (assumed or self-reported); the role needs level {to} ({'prerequisite' if imp == 'prerequisite' else imp}).")
        if best:
            res = best["resource"]
            step.resource = {"resource_id": res.resource_id, "title": res.title, "provider": res.provider, "format": res.format,
                             "unit_minutes": res.unit_minutes, "total_minutes": res.total_minutes, "chunkable": res.chunkable,
                             "cost_usd": res.cost_usd, "url": res.url, "verified": res.verified, "note": res.note, "origin": res.origin}
            step.score = best["S"]
            step.score_detail = {"x": best["x"], "alphas": best["alphas"], "parts": best["parts"], "coverage": best["coverage"], "missing": best["missing"]}
            p = best["parts"]
            why = []
            if res.cost_usd == 0:
                why.append("free")
            if p["connectivity"] >= 0.9:
                why.append("works with your connection" if ctx["internet"] != "reliable" else "no connection issues")
            if p["device"] >= 1:
                why.append("works on your device")
            if p.get("session") is not None and p["session"] >= 0.85:
                why.append("matches your session-length preference")
            if p.get("format") is not None and p["format"] >= 0.99:
                why.append("matches your preferred format")
            if why:
                step.reasons.append("Chosen resource: " + ", ".join(why) + f". Score {best['S']:.2f}" + (f" (partial: {', '.join(best['missing'])} not observed)." if best["missing"] else "."))
            step.alternatives = [{"resource_id": r["resource"].resource_id, "title": r["resource"].title, "score": round(r["S"], 3),
                                  "url": r["resource"].url, "origin": r["resource"].origin, "provider": r["resource"].provider,
                                  "note": r["resource"].note} for r in rows[1:4]]
            step.study_note = _study_note(plan_style, step.resource) + _approach_note(ctx, step.resource)
        else:
            step.reasons.append("No eligible resource fits your constraints for this skill yet.")
        for ex in excluded:
            step.reasons.append(f"Not used: {ex['title']} ({ex['reason']}).")
        steps.append(step)
        excluded_all.extend(excluded)

    total_hours = sum(s.hours for s in steps)
    core_hours = sum(s.hours for s in steps if s.importance != "recommended")
    weeks_needed = math.ceil(total_hours / pace) if pace else 0
    core_weeks = math.ceil(core_hours / pace) if pace else 0
    feasible = all(not s.beyond_timeframe for s in steps if s.importance != "recommended")

    alternatives = []
    if not feasible:
        months_needed = math.ceil(core_weeks / config.WEEKS_PER_MONTH)
        hours_needed = math.ceil(core_hours / (weeks_avail * config.UTILISATION))
        fit = [s.skill_name for s in steps if not s.beyond_timeframe and s.importance != "recommended"]
        alternatives.append(f"Extend the timeframe to about {months_needed} months at your current hours.")
        alternatives.append(f"Or study about {hours_needed} hours a week to finish in {ctx['timeframe_months']} months.")
        if fit:
            alternatives.append("Or keep the deadline and treat what fits as phase 1: " + ", ".join(fit) + ".")
    else:
        spare = usable - total_hours
        if deferred_rec:
            alternatives.append("After this plan, next best skills: " + ", ".join(deferred_rec) + ".")
        if spare > 0:
            alternatives.append(f"You have about {round(spare)} spare hours of buffer in your timeframe.")
    gaps = [s.skill_name for s in steps if s.resource is None]
    if gaps:
        alternatives.append("No eligible resource for: " + ", ".join(gaps) + ". Shared laptop access (library, hub, friend) or a small budget would unlock these.")

    flags = []
    if not feasible:
        ratio = core_weeks / weeks_avail
        flags.append({"level": 3 if ratio > 1.5 else 2, "kind": "opportunity cost", "text": f"Core plan needs about {core_weeks} weeks but you have {weeks_avail}."})
    if gaps:
        flags.append({"level": 3, "kind": "coverage gap", "text": "No eligible resource for " + ", ".join(gaps) + "."})
    if any(s.resource and s.resource["cost_usd"] > 0 for s in steps):
        flags.append({"level": 1, "kind": "financial", "text": "Plan includes a paid resource within your budget."})
    key_unknown = [a for a in assumptions if any(k in a for k in ("hours per week", "timeframe", "budget", "internet", "device"))]
    if len(key_unknown) >= 3:
        flags.append({"level": 2, "kind": "unknown context", "text": f"{len(key_unknown)} key constraints are assumed, so treat this plan as provisional."})
    if not pack.reviewed:
        flags.append({"level": 1, "kind": "unreviewed domain pack", "text": "Domain facts and resource scores have not been signed off by a domain reviewer."})
    risk_level = max([f["level"] for f in flags], default=0)       # maximum-factor override (blueprint 8.1)

    known_key = [k for k in ("hours_per_week", "timeframe_months", "budget", "internet", "device") if k in values]
    confidence = (0.4 + 0.6 * len(known_key) / 5) * (1.0 if pack.reviewed else 0.9)

    facts_used = []
    seen = set()
    for req in role.requirements:
        if req["skill_id"] in included:
            for f in pack.facts_for_requirement(req):
                if f.fact_id not in seen:
                    seen.add(f.fact_id)
                    n, pend = pack.support([f])
                    facts_used.append({"fact_id": f.fact_id, "statement": f.statement, "independent_sources": n, "pending": pend, "reviewed": f.reviewed})

    return Pathway(pathway_id=f"pw_{version}", role_id=role_id, role_name=role.name, version=version, steps=steps,
                   total_hours=total_hours, core_hours=core_hours, usable_hours=usable, weeks_needed=weeks_needed,
                   weeks_available=weeks_avail, feasible=feasible, pace_hours_per_week=pace, session_plan=plan_style,
                   assumptions=assumptions, risk_flags=flags, risk_level=risk_level, confidence=confidence,
                   alternatives=alternatives, deferred_recommended=deferred_rec, interactions=interactions or [],
                   facts_used=facts_used, context_values=dict(values), advisory=role.advisory)


def search_links(skill, ctx):
    """Always-valid fallback: YouTube search links built from the skill. No API key needed."""
    from urllib.parse import quote_plus
    base = skill.search_query or skill.name
    pref = ctx.get("session_length_pref")
    variants = [("Search YouTube", f"{base} tutorial for beginners")]
    if pref == "short":
        variants = [("Search short YouTube lessons", f"{base} beginner short lessons")]
    elif pref == "long":
        variants = [("Search full YouTube courses", f"{base} full course for beginners")]
    return [{"label": lab, "url": "https://www.youtube.com/results?search_query=" + quote_plus(q)} for lab, q in variants]


def explainer_links(skill):
    """Quick-explainer searches on social platforms. Search links only: these platforms do not offer open search APIs,
    and the content is unvetted, so it is shown as 'quick explainers', never scored like a course."""
    from urllib.parse import quote_plus
    q = skill.search_query or skill.name
    tag = "".join(ch for ch in q.lower() if ch.isalnum())
    return [{"label": "TikTok", "url": "https://www.tiktok.com/search?q=" + quote_plus(q + " explained")},
            {"label": "Instagram", "url": f"https://www.instagram.com/explore/tags/{tag}/"},
            {"label": "X", "url": "https://x.com/search?q=" + quote_plus(q + " beginners")},
            {"label": "Facebook", "url": "https://www.facebook.com/search/top?q=" + quote_plus(q)},
            {"label": "DEV articles", "url": "https://dev.to/search?q=" + quote_plus(q)}]


def signature(pw):
    """What the learner would experience: used to measure how much an answer changes the plan."""
    sig = {("feasible", pw.feasible), ("weeks_bucket", pw.weeks_needed // 4), ("style", pw.session_plan["style"])}
    for s in pw.steps:
        sig.add(("step", s.skill_id, s.resource["resource_id"] if s.resource else None))
    return sig


def plan_utility(pw):
    """Value-weighted mean resource score of steps finished inside the timeframe."""
    num = den = 0.0
    for s in pw.steps:
        w = IMPORTANCE_WEIGHT[s.importance]
        den += w
        if not s.beyond_timeframe and s.score is not None:
            num += w * s.score
    return num / den if den else 0.0


def diff_pathways(old, new):
    if old is None:
        return []
    o = {s.skill_id: (s.resource["title"] if s.resource else None) for s in old.steps}
    n = {s.skill_id: (s.resource["title"] if s.resource else None) for s in new.steps}
    names = {s.skill_id: s.skill_name for s in old.steps + new.steps}
    out = []
    for sid in n:
        if sid not in o:
            out.append(f"Added: {names[sid]}")
        elif o[sid] != n[sid]:
            out.append(f"{names[sid]}: switched resource to '{n[sid]}'" if n[sid] else f"{names[sid]}: no eligible resource now")
    for sid in o:
        if sid not in n:
            out.append(f"Removed: {names[sid]}")
    if old.feasible != new.feasible:
        out.append("Feasibility changed: " + ("now fits your timeframe." if new.feasible else "no longer fits your timeframe."))
    if old.weeks_needed != new.weeks_needed:
        out.append(f"Time needed changed from {old.weeks_needed} to {new.weeks_needed} weeks.")
    return out


# --- Context interactions (blueprint section 6): I(A,B) = U(A,B) - U(A) - U(B) + U(empty) ---
CANDIDATE_PAIRS = [
    (("internet", "unreliable"), ("format_pref", "short_video")),
    (("budget", "none"), ("internet", "unreliable")),
    (("hours_per_week", 3), ("session_length_pref", "long")),
    (("electricity", "unstable"), ("session_length_pref", "long")),
    (("device", "phone_only"), ("format_pref", "interactive")),
]


def interaction_effects(pack, role_id, values):
    base = dict(values)
    for k in [p for pair in CANDIDATE_PAIRS for p in (pair[0][0], pair[1][0])]:
        base.pop(k, None)                     # evaluate each pair against an otherwise neutral baseline
    U = lambda extra: plan_utility(build_pathway(pack, role_id, {**base, **extra}))
    u0 = U({})
    out = []
    for (da, va), (db, vb) in CANDIDATE_PAIRS:
        ua, ub, uab = U({da: va}), U({db: vb}), U({da: va, db: vb})
        i = uab - ua - ub + u0
        outcome = "accept" if abs(i) >= config.INTERACTION_ACCEPT else ("defer" if abs(i) >= config.INTERACTION_DEFER else "reject")
        kind = "complementary" if i > 0 else "conflicting" if i < 0 else "none"
        out.append({"a": f"{da}={va}", "b": f"{db}={vb}", "I": round(i, 4), "outcome": outcome, "kind": kind})
    return out


def explain_markdown(pw):
    lines = [f"### Why this plan for **{pw.role_name}**", ""]
    lines.append(f"- Pace: **{pw.pace_hours_per_week:.1f} h/week** planned (85% of your stated time as a buffer). Core plan needs **{pw.core_hours:.0f} h**; you have about **{pw.usable_hours:.0f} h** in {pw.weeks_available} weeks.")
    lines.append(f"- Verdict: {'fits your timeframe' if pw.feasible else 'does not fit your timeframe as stated'}.")
    if pw.assumptions:
        lines.append("- Assumptions I made (correct any of them on the left):")
        lines += [f"  - {a}" for a in pw.assumptions]
    lines.append("")
    for s in pw.steps:
        lines.append(f"**{s.skill_name}** ({s.importance})")
        lines += [f"- {r}" for r in s.reasons]
        lines.append(f"- Evidence: {s.independent_sources} independent source group(s)" + (f"; excluded (not valid yet): {', '.join(s.pending_sources)}" if s.pending_sources else "") + ".")
        lines.append("")
    return "\n".join(lines)


def plain_text(pw):
    out = [f"Plan for {pw.role_name}. About {pw.weeks_needed} weeks at {pw.pace_hours_per_week:.1f} hours a week. Fits timeframe: {pw.feasible}."]
    for s in pw.steps:
        r = s.resource["title"] if s.resource else "no eligible resource"
        out.append(f"Weeks {s.start_week}-{s.end_week}: {s.skill_name} using {r}. {s.study_note} Done when: {s.completion_criteria}")
    return "\n".join(out)
