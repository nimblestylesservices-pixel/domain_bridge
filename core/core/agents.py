"""Agent layer. Four agents cooperate in a state graph; a fifth (the coach) runs on a schedule (core/coach.py).

  Planner  : builds the pathway by calling the deterministic engine as a tool
  Scout    : finds live resources (YouTube), has the model rate them in ONE call, drops dead links
  Verifier : re-checks the plan against the learner's constraints and the link health; sends it back to the Planner if anything fails
  Guide    : the conversational agent (core/engine.py): interviews, discovery, next-best question

Design rule: agents decide WHAT to do and talk; deterministic tools make the decisions that must be correct.
This also keeps the free-tier model budget tiny: planning, scoring and verifying use no model calls at all.
LangGraph runs the graph when installed; the same nodes run in a plain loop otherwise."""
import importlib.util
from typing import Any, TypedDict
from . import config
from .decision import eligibility, effective_ctx
from .live_resources import discover, duration_bucket
from .pathway import build_pathway


class PlanState(TypedDict, total=False):
    pack: Any
    role: str
    values: dict
    ctx: dict
    version: int
    interactions: Any
    banned: list
    trace: list
    attempts: int
    pathway: Any
    extras: Any
    notes: list
    issues: list


def verify_pathway(pack, pw, ctx, extras=None, link_ok=None):
    """Return a list of issues. An issue with 'ban' names a resource to remove before re-planning."""
    issues = []
    lookup = {r.resource_id: r for r in pack.resources}
    for lst in (extras or {}).values():
        lookup.update({r.resource_id: r for r in lst})
    order = [s.skill_id for s in pw.steps]
    for s in pw.steps:
        for pre in pack.skills[s.skill_id].prerequisites:
            if pre["skill"] in order and order.index(pre["skill"]) > order.index(s.skill_id):
                issues.append({"kind": "prerequisite order", "skill": s.skill_id, "detail": f"{pre['skill']} must come first"})
        if s.resource:
            res = lookup.get(s.resource["resource_id"])
            if res is not None:
                ok, why = eligibility(res, pack.sources.get(res.source_id), ctx)
                if not ok:
                    issues.append({"kind": "constraint", "skill": s.skill_id, "detail": why, "ban": res.resource_id})
            if s.resource.get("origin") == "live" and link_ok and link_ok(s.resource["url"]) is False:
                issues.append({"kind": "dead link", "skill": s.skill_id, "detail": s.resource["url"], "ban": s.resource["resource_id"]})
    role = pack.roles[pw.role_id]
    if role.advisory and not pw.advisory:
        issues.append({"kind": "missing advisory", "skill": None, "detail": "safety advisory must be shown"})
    if abs(sum(s.hours for s in pw.steps) - pw.total_hours) > 1e-6:
        issues.append({"kind": "hours mismatch", "skill": None, "detail": "step hours do not add up"})
    return issues


class PlanningAgents:
    def __init__(self, provider, yt=None, link_checker=None, live_cache=None, use_langgraph=None):
        self.provider, self.yt, self.links = provider, yt, link_checker
        self.live = live_cache if live_cache is not None else {}
        if use_langgraph is None:
            use_langgraph = importlib.util.find_spec("langgraph") is not None
        self.graph = self._compile() if use_langgraph else None

    # -------- nodes (each returns a partial state update)
    def planner(self, st):
        pw = build_pathway(st["pack"], st["role"], st["values"], version=st.get("version", 1), interactions=st.get("interactions"),
                           extras=st.get("extras"), banned=set(st.get("banned", [])))
        return {"pathway": pw, "trace": st.get("trace", []) + [{"agent": "planner", "did": f"built pathway with {len(pw.steps)} steps (extras: {sum(len(v) for v in (st.get('extras') or {}).values())}, banned: {len(st.get('banned', []))})"}]}

    def scout(self, st):
        pw, ctx = st["pathway"], st["ctx"]
        if not self.yt:
            return {"extras": None, "trace": st.get("trace", []) + [{"agent": "scout", "did": "no YouTube key: skipped live search (search links still shown)"}]}
        bucket = duration_bucket(ctx.get("session_length_pref"))
        need = [s.skill_id for s in pw.steps if (s.skill_id, bucket) not in self.live]
        notes = []
        if need:
            new, notes = discover(self.yt, self.provider, st["pack"], need, ctx, verify=(self.links.check if self.links else None))
            if not notes:
                for sid in need:
                    self.live[(sid, bucket)] = new.get(sid, [])
        extras = {s.skill_id: self.live[(s.skill_id, bucket)] for s in pw.steps if (s.skill_id, bucket) in self.live}
        found = sum(len(v) for v in extras.values())
        return {"extras": extras, "notes": notes, "trace": st.get("trace", []) + [{"agent": "scout", "did": f"searched {len(need)} skills, {found} candidate videos after rating and link checks" + (f"; {notes[0]}" if notes else "")}]}

    def verifier(self, st):
        issues = verify_pathway(st["pack"], st["pathway"], st["ctx"], st.get("extras"), self.links.check if self.links else None)
        banned = list(st.get("banned", [])) + [i["ban"] for i in issues if i.get("ban")]
        did = "plan passed all checks" if not issues else f"found {len(issues)} issue(s): " + "; ".join(f"{i['kind']} ({i['detail']})" for i in issues[:3])
        return {"issues": issues, "banned": banned, "attempts": st.get("attempts", 0) + (1 if issues else 0),
                "trace": st.get("trace", []) + [{"agent": "verifier", "did": did}]}

    # -------- orchestration
    def _next_after_plan0(self, st):
        return "scout" if self.yt else "verify"

    def _next_after_verify(self, st):
        return "plan1" if st.get("issues") and st.get("attempts", 0) < 2 and any(i.get("ban") for i in st["issues"]) else "end"

    def _compile(self):
        try:
            from langgraph.graph import StateGraph, END
        except ImportError:
            return None
        g = StateGraph(PlanState)
        g.add_node("plan0", self.planner)
        g.add_node("scout", self.scout)
        g.add_node("plan1", self.planner)
        g.add_node("verify", self.verifier)
        g.set_entry_point("plan0")
        g.add_conditional_edges("plan0", self._next_after_plan0, {"scout": "scout", "verify": "verify"})
        g.add_edge("scout", "plan1")
        g.add_edge("plan1", "verify")
        g.add_conditional_edges("verify", self._next_after_verify, {"plan1": "plan1", "end": END})
        return g.compile()

    def _run_plain(self, st):
        st = {**st, **self.planner(st)}
        if self.yt:
            st = {**st, **self.scout(st)}
            st = {**st, **self.planner(st)}
        st = {**st, **self.verifier(st)}
        while self._next_after_verify(st) == "plan1":
            st = {**st, **self.planner(st)}
            st = {**st, **self.verifier(st)}
        return st

    def run(self, pack, role, values, version=1, interactions=None):
        ctx, _ = effective_ctx(values)
        st = {"pack": pack, "role": role, "values": values, "ctx": ctx, "version": version, "interactions": interactions, "banned": [], "trace": [], "attempts": 0}
        out = self.graph.invoke(st) if self.graph else self._run_plain(st)
        return out
