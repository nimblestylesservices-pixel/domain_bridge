"""Context service: learner facts with confidence and provenance (blueprint 5.5).
Rules: keep self-reported / inferred / demonstrated distinct; never silently overwrite a
conflicting value; missing is unknown, not false or zero."""
from datetime import datetime, timezone
from . import config
from dataclasses import asdict
from .schemas import ContextItem, ContextUpdate


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ContextStore:
    def __init__(self):
        self.items = {}
        self.conflicts = []       # [{"dimension","old","new","quote","evidence_type","confidence"}]
        self.goal_role = None
        self.goal_text = ""
        self.role_candidates = []     # role ids the learner must choose between (ambiguous goal)
        self.version = 0
        self.asked = []           # dimensions already asked this session

    # -- reading --------------------------------------------------------------
    def values(self):
        return {k: v.value for k, v in self.items.items()}

    def confidence(self, dim):
        it = self.items.get(dim)
        return it.confidence if it else 0.0

    def known(self, dim):
        return dim in self.items and self.items[dim].confidence >= config.CONF_KNOWN

    # -- writing --------------------------------------------------------------
    def _set(self, dim, value, evidence_type, confidence, source):
        old = self.items.get(dim)
        item = ContextItem(dim, value, evidence_type, confidence, source, _now())
        if old:
            item.history = old.history + [{"value": old.value, "evidence_type": old.evidence_type, "observed_at": old.observed_at}]
        self.items[dim] = item
        self.version += 1

    def propose(self, updates, source="chat"):
        """LLM/rule extraction proposes; this validates. Returns (applied, conflicts)."""
        applied, conflicts = [], []
        for u in updates:
            cur = self.items.get(u.dimension)
            if cur is None:
                self._set(u.dimension, u.value, u.evidence_type, u.confidence, source)
                applied.append(u)
            elif cur.value == u.value:
                if u.confidence > cur.confidence:
                    self._set(u.dimension, u.value, u.evidence_type, u.confidence, source)
            else:
                c = dict(dimension=u.dimension, old=cur.value, new=u.value, quote=u.quote,
                         evidence_type=u.evidence_type, confidence=u.confidence)
                conflicts.append(c)
        self.conflicts.extend(conflicts)
        return applied, conflicts

    def answer(self, dim, value, source="answer", evidence="self_reported"):
        """Direct answer or correction from the learner: explicit, so it overwrites (history is kept)."""
        self._set(dim, value, evidence, config.EVIDENCE_CONF.get(evidence, 0.9) if evidence != "self_reported" else 0.9, source)
        self.conflicts = [c for c in self.conflicts if c["dimension"] != dim]

    def resolve_conflict(self, index, accept_new):
        c = self.conflicts.pop(index)
        if accept_new:
            self._set(c["dimension"], c["new"], c["evidence_type"], max(c["confidence"], 0.8), "conflict_resolved")
        return c

    def forget(self, dim):
        if dim in self.items:
            del self.items[dim]
            self.version += 1

    def set_goal(self, role_id, text="", pack=None):
        """Set the goal. Skill levels belong to a domain, so levels for skills the new domain
        does not have are dropped; everything else (constraints, preferences) carries over."""
        self.goal_role = role_id
        self.goal_text = text or self.goal_text
        self.role_candidates = []
        if pack is not None:
            for dim in [d for d in self.items if d.startswith("skill:") and d.split(":", 1)[1] not in pack.skills]:
                del self.items[dim]
        self.version += 1

    # -- serialisation (chat channels keep one session per user) --------------------
    def to_dict(self):
        return {"items": {k: asdict(v) for k, v in self.items.items()}, "conflicts": self.conflicts, "goal_role": self.goal_role,
                "goal_text": self.goal_text, "role_candidates": self.role_candidates, "version": self.version, "asked": self.asked}

    @classmethod
    def from_dict(cls, d):
        st = cls()
        st.items = {k: ContextItem(**v) for k, v in d.get("items", {}).items()}
        st.conflicts, st.goal_role = d.get("conflicts", []), d.get("goal_role")
        st.goal_text, st.role_candidates = d.get("goal_text", ""), d.get("role_candidates", [])
        st.version, st.asked = d.get("version", 0), d.get("asked", [])
        return st
