"""Decision service: eligibility, evidence scoring and resource ranking.

Implements blueprint 7.2-7.4: hard eligibility first, provenance grouping, a weighted
geometric score over R (source reliability), Q (quality), A (applicability to THIS learner),
T (temporal relevance), C (confidence), with bounded rule-based weight adaptation.
Missing dimensions are never zero: they are left out and the score is labelled partial."""
import math
from datetime import date
from . import config

CONN_FIT = {
    "reliable": {"offline_ok": 1, "download_ok": 1, "light": 1, "streaming": 1},
    "unreliable": {"offline_ok": 1, "download_ok": 0.9, "light": 0.8, "streaming": 0.4},
    "offline_mostly": {"offline_ok": 1, "download_ok": 0.8, "light": 0.3, "streaming": 0.0},
}
DEVICE_FIT = {
    "phone_only": {"phone_ok": 1, "low_laptop": 0, "standard_laptop": 0},
    "old_laptop": {"phone_ok": 1, "low_laptop": 1, "standard_laptop": 0.6},
    "good_laptop": {"phone_ok": 1, "low_laptop": 1, "standard_laptop": 1},
}
SESSION_MAX = {"short": 15, "medium": 45, "long": 120}
_F = frozenset
FORMAT_ADJ = {
    _F(["short_video", "interactive"]): 0.7, _F(["interactive", "project"]): 0.8, _F(["project", "reading"]): 0.5,
    _F(["short_video", "reading"]): 0.5, _F(["long_video_course", "live_workshop"]): 0.7,
    _F(["long_video_course", "interactive"]): 0.6, _F(["long_video_course", "short_video"]): 0.5,
    _F(["live_workshop", "interactive"]): 0.6, _F(["interactive", "reading"]): 0.6,
}
PREF_TO_FORMAT = {"short_video": "short_video", "interactive": "interactive", "reading": "reading",
                  "long_course": "long_video_course", "project": "project"}


def effective_ctx(values):
    """Fill unknowns with documented defaults and report every assumption."""
    ctx, assumptions = dict(values), []
    for k, default in config.DEFAULTS.items():
        if k not in ctx:
            ctx[k] = default
            assumptions.append(f"{k.replace('_', ' ')} unknown, assumed '{default}'")
    return ctx, assumptions


def eligibility(res, src, ctx):
    if src is None:
        return False, "no source record"
    if src.status != "valid":
        return False, f"source is '{src.status}'"
    if src.reliability < config.MIN_SOURCE_RELIABILITY:
        return False, "source reliability below threshold"
    cap = config.BUDGET_CAP_USD[ctx["budget"]]
    if res.cost_usd > cap:
        return False, f"costs ${res.cost_usd:g}, above your budget ('{ctx['budget']}')"
    if DEVICE_FIT[ctx["device"]][res.device_needs] == 0:
        return False, "needs a laptop and you only have a phone"
    if CONN_FIT[ctx["internet"]][res.connectivity] == 0:
        return False, "needs streaming and your internet is mostly offline"
    return True, None


def format_fit(res_format, pref):
    want = PREF_TO_FORMAT.get(pref)
    if want is None:
        return None
    if want == res_format:
        return 1.0
    return FORMAT_ADJ.get(_F([want, res_format]), 0.4)


def session_fit(res, pref):
    if pref not in SESSION_MAX:
        return None
    if res.unit_minutes <= SESSION_MAX[pref]:
        return 1.0 if (pref != "long" or res.unit_minutes >= 20) else 0.85
    return 0.75 if res.chunkable else 0.35


def applicability(res, ctx):
    """A: how well this resource fits THIS learner. Splits into constraint fit and preference fit."""
    cost_cap = config.BUDGET_CAP_USD[ctx["budget"]]
    cost_fit = 1.0 if res.cost_usd == 0 else max(0.5, 1 - 0.4 * res.cost_usd / max(cost_cap, 1))
    power_fit = 0.85 if (ctx["electricity"] == "unstable" and res.device_needs != "phone_ok") else 1.0
    parts = {
        "connectivity": CONN_FIT[ctx["internet"]][res.connectivity],
        "device": DEVICE_FIT[ctx["device"]][res.device_needs],
        "cost": cost_fit,
        "power": power_fit,
    }
    feas = 1.0
    for v in parts.values():
        feas *= v
    ff, sf = format_fit(res.format, ctx.get("format_pref")), session_fit(res, ctx.get("session_length_pref"))
    pref_terms = [x for x in (ff, sf) if x is not None]
    pref = None
    if pref_terms:
        pref = math.prod(pref_terms) ** (1 / len(pref_terms))
        hist = ctx.get("completion_history")
        if hist == "drops_long" and res.unit_minutes > 45 and not res.chunkable:
            pref *= 0.75
        elif hist == "drops_long" and res.unit_minutes > 45:
            pref *= 0.9
    parts.update({"format": ff, "session": sf, "preference": pref, "feasibility": feas})
    A = feas if pref is None else (feas ** 0.5) * (pref ** 0.5)
    return A, parts


def temporal(res, src):
    stamp = res.published or src.last_checked or src.date
    if not stamp:
        return None
    try:
        age = (date.today() - date.fromisoformat(stamp[:10])).days / 365.25
    except ValueError:
        return None
    return 0.5 ** (max(age, 0) / config.T_HALF_LIFE_YEARS)


def evidence_dims(res, src, ctx):
    A, parts = applicability(res, ctx)
    # a resource without a concrete link is a placeholder: the learner cannot act on it yet, so confidence is lower
    c = res.confidence * (1.0 if res.verified else 0.85) * (1.0 if res.url else 0.6)
    x = {"R": src.reliability, "Q": res.quality, "A": A, "T": temporal(res, src), "C": c}
    return {"x": x, "parts": parts}


def adaptive_alphas(ctx):
    """m_k = clip(1 + sum(delta), m_min, m_max); alpha_k = base_k * m_k / sum (blueprint 7.4)."""
    delta = {k: 0.0 for k in config.EVIDENCE_DIMS}
    for dim, val, ev_dim, d in config.ADAPT_RULES:
        if ctx.get(dim) == val:
            delta[ev_dim] += d
    m = {k: min(max(1 + delta[k], config.M_MIN), config.M_MAX) for k in delta}
    raw = {k: config.BASE_ALPHA[k] * m[k] for k in m}
    tot = sum(raw.values())
    return {k: raw[k] / tot for k in raw}


def weighted_geometric(x, alphas):
    """S = prod x_k^alpha_k over OBSERVED dimensions with renormalised weights."""
    obs = {k: v for k, v in x.items() if v is not None}
    coverage = len(obs) / len(x)
    if len(obs) < config.MIN_EVIDENCE_DIMS:
        return None, coverage, obs
    wsum = sum(alphas[k] for k in obs)
    s = 1.0
    for k, v in obs.items():
        s *= max(v, 0.0) ** (alphas[k] / wsum)
    return s, coverage, obs


def rank_resources(pack, skill_id, ctx, extras=None, banned=None):
    """Eligibility -> scoring -> ranking. Excluded items keep their reason for the audit trail.
    `extras` are live-discovered candidates; they go through exactly the same gates as curated ones."""
    alphas = adaptive_alphas(ctx)
    rows, excluded = [], []
    for res in list(pack.resources_for(skill_id)) + list((extras or {}).get(skill_id, [])):
        if banned and res.resource_id in banned:
            excluded.append({"resource_id": res.resource_id, "title": res.title, "reason": "removed by the verifier (link did not check out)"})
            continue
        src = pack.sources.get(res.source_id)
        ok, reason = eligibility(res, src, ctx)
        if not ok:
            excluded.append({"resource_id": res.resource_id, "title": res.title, "reason": reason})
            continue
        dims = evidence_dims(res, src, ctx)
        s, cov, obs = weighted_geometric(dims["x"], alphas)
        if s is None:
            excluded.append({"resource_id": res.resource_id, "title": res.title, "reason": "too little evidence to score"})
            continue
        rows.append({"resource": res, "S": s, "coverage": cov, "x": dims["x"], "parts": dims["parts"],
                     "alphas": alphas, "missing": [k for k, v in dims["x"].items() if v is None]})
    rows.sort(key=lambda r: (-r["S"], r["resource"].resource_id))
    return rows, excluded
