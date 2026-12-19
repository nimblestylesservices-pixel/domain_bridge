"""Pack validation, shared by the tests and the pack-builder agent. Returns a list of problems (empty = valid)."""
from . import config
from .discovery import TRAITS


def validate_pack(raw):
    errs = []
    skills = {s["skill_id"]: s for s in raw.get("skills", [])}
    srcs = {s["source_id"] for s in raw.get("sources", [])}
    facts = {f["fact_id"] for f in raw.get("facts", [])}
    if "src_youtube_live" not in srcs:
        errs.append("missing source src_youtube_live")
    for s in skills.values():
        h = s.get("hours_by_level", [])
        if len(h) != 4 or h[0] != 0 or h != sorted(h):
            errs.append(f"{s['skill_id']}: hours_by_level must be 4 increasing numbers starting at 0")
        for p in s.get("prerequisites", []):
            if p["skill"] not in skills:
                errs.append(f"{s['skill_id']}: unknown prerequisite {p['skill']}")
        if not s.get("search_query"):
            errs.append(f"{s['skill_id']}: missing search_query")
        if not any(r["skill_id"] == s["skill_id"] for r in raw.get("resources", [])):
            errs.append(f"{s['skill_id']}: no resources")
    for r in raw.get("resources", []):
        if r["skill_id"] not in skills or r["source_id"] not in srcs:
            errs.append(f"resource {r['resource_id']}: unknown skill or source")
    for role in raw.get("roles", []):
        if not role.get("traits") or not set(role["traits"]) <= set(TRAITS):
            errs.append(f"role {role['role_id']}: traits must use {sorted(TRAITS)}")
        for q in role.get("requirements", []):
            if q["skill_id"] not in skills or not all(f in facts for f in q.get("fact_ids", [])):
                errs.append(f"role {role['role_id']}: bad requirement {q.get('skill_id')}")
    seen, stack = set(), []

    def visit(n):
        if n in stack:
            errs.append(f"prerequisite cycle at {n}")
            return
        if n in seen or n not in skills:
            return
        stack.append(n)
        for p in skills[n].get("prerequisites", []):
            visit(p["skill"])
        stack.pop()
        seen.add(n)
    for n in skills:
        visit(n)
    return errs
