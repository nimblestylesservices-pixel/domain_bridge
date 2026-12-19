"""Evaluation/audit service (blueprint 11.2): every decision is logged with its inputs, rules,
evidence and alternatives so any recommendation can be traced and replayed."""
import json
import uuid
from datetime import datetime, timezone
from . import config


class AuditLog:
    def __init__(self, path=None, write_file=True):
        self.records = []
        self.path = path or config.AUDIT_PATH
        self.write_file = write_file

    def record(self, trigger, pathway, context_version, interactions=None):
        rec = {
            "decision_id": uuid.uuid4().hex[:10],
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "trigger": trigger,
            "inputs": {"context_version": context_version, "context": pathway.context_values, "assumptions": pathway.assumptions},
            "rules_applied": [
                "hard eligibility: source status/reliability, budget, device, connectivity",
                "prerequisite closure and topological ordering",
                "weighted geometric evidence score over R,Q,A,T,C with bounded adaptive weights",
                f"utilisation buffer {config.UTILISATION:.0%}; risk = maximum-factor override",
            ],
            "evidence_used": [
                {"skill": s.skill_id, "resource": s.resource["resource_id"] if s.resource else None,
                 "score": round(s.score, 3) if s.score is not None else None,
                 "dims": {k: (round(v, 3) if v is not None else None) for k, v in s.score_detail.get("x", {}).items()},
                 "independent_source_groups": s.independent_sources}
                for s in pathway.steps],
            "alternatives": [{"skill": s.skill_id, "alternatives": s.alternatives, "excluded": s.excluded} for s in pathway.steps],
            "interactions": interactions or [],
            "output": {"feasible": pathway.feasible, "weeks_needed": pathway.weeks_needed, "weeks_available": pathway.weeks_available,
                       "risk_level": pathway.risk_level, "confidence": round(pathway.confidence, 2),
                       "steps": [s.skill_id for s in pathway.steps]},
        }
        self.records.append(rec)
        if self.write_file:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec) + "\n")
            except OSError:
                pass
        return rec
