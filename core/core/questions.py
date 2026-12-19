"""Question selector (blueprint 5.3-5.4): relevance screening, decision-impact priority, stopping rule.

MVP heuristic (blueprint-sanctioned stand-in for full EVI):
  priority(q) = decision_impact x uncertainty x answerability - lambda x user_effort
where decision_impact = how much the learner-facing plan would change across the plausible
answers (mean pairwise distance between plan signatures, uniform prior over answers).
Critical constraints bypass the relevance cut-off and the stopping threshold."""
from dataclasses import dataclass
from itertools import combinations
from . import config
from .pathway import build_pathway, signature


@dataclass
class Candidate:
    dim: str
    question: str
    options: list
    relevance: float
    classification: str       # retain | defer | exclude
    impact: float
    uncertainty: float
    priority: float
    critical: bool
    reason: str


def _distance(a, b):
    union = a | b
    return 1 - len(a & b) / len(union) if union else 0.0


def decision_impact(pack, role_id, values, dim, options):
    sigs = []
    for val, _ in options:
        sigs.append(signature(build_pathway(pack, role_id, {**values, dim: val})))
    pairs = list(combinations(sigs, 2))
    return sum(_distance(a, b) for a, b in pairs) / len(pairs) if pairs else 0.0


def rank_questions(pack, library, store):
    if not store.goal_role:
        return []
    values = store.values()
    out = []
    for name, d in library.dims.items():
        rel, cls = library.relevance(name)
        if cls == "exclude":
            continue
        if store.known(name) or name in store.asked:
            continue
        unc = 1.0 if name not in store.items else 1 - store.confidence(name)
        impact = decision_impact(pack, store.goal_role, values, name, d.options)
        prio = impact * unc * d.answerability - config.LAMBDA_EFFORT * d.effort
        if cls == "defer":
            prio *= config.DEFER_PENALTY
        reason = (f"Changes the plan by about {impact:.0%} across plausible answers" if impact > 0 else "Little effect on the plan")
        if d.critical:
            reason = "Critical constraint: " + reason.lower()
        out.append(Candidate(name, d.question, d.options, rel, cls, impact, unc, prio, d.critical, reason))
    out.sort(key=lambda c: (not c.critical, -c.priority))
    return out


def next_question(pack, library, store):
    """Return the next question, or None when the stopping rule fires."""
    cands = rank_questions(pack, library, store)
    critical = [c for c in cands if c.critical]
    if critical:
        return critical[0]
    if len(store.asked) >= config.MAX_QUESTIONS:
        return None
    useful = [c for c in cands if c.priority > config.STOP_THRESHOLD]
    return useful[0] if useful else None
