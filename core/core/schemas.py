"""Minimum entities from blueprint section 13 as plain dataclasses."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import Any, Optional


@dataclass
class Source:
    source_id: str
    organisation: str
    title: str
    source_type: str
    reliability: float
    dependency_group: str            # sources in the same group are NOT independent corroboration
    url: Optional[str] = None
    date: Optional[str] = None
    last_checked: Optional[str] = None
    status: str = "valid"            # valid | pending | expired | invalid
    note: str = ""


@dataclass
class DomainFact:
    fact_id: str
    domain_id: str
    statement: str
    type: str
    scope: str
    source_ids: list
    confidence: float
    version: int = 1
    reviewed: bool = False


@dataclass
class Skill:
    skill_id: str
    name: str
    hours_by_level: list             # cumulative hours to reach level 0..3
    prerequisites: list              # [{"skill": id, "min_level": n}]
    completion_criteria: str
    order: int
    askable: bool = False
    question_label: str = ""
    search_query: str = ""           # used for live search and fallback YouTube search links
    concept: bool = False            # True if learning needs no laptop practice (theory-heavy)


@dataclass
class Resource:
    resource_id: str
    skill_id: str
    title: str
    provider: str
    format: str                      # short_video | long_video_course | interactive | reading | project | live_workshop
    unit_minutes: int                # natural continuous unit (lesson / lecture / exercise)
    total_minutes: int
    chunkable: bool                  # can be split into shorter sittings
    cost_usd: float
    connectivity: str                # offline_ok | download_ok | light | streaming
    device_needs: str                # phone_ok | low_laptop | standard_laptop
    source_id: str
    quality: float
    confidence: float
    verified: bool = False
    url: Optional[str] = None
    note: str = ""
    origin: str = "curated"          # curated | live
    published: Optional[str] = None  # ISO date; gives the T (temporal) dimension for live results


@dataclass
class Role:
    role_id: str
    name: str
    aliases: list
    requirements: list               # [{"skill_id","target_level","importance","fact_ids"}]
    summary: str = ""
    traits: dict = field(default_factory=dict)   # interest profile used by discovery
    advisory: str = ""
    family: str = ""
    family_label: str = ""


@dataclass
class ContextUpdate:
    dimension: str
    value: Any
    evidence_type: str = "self_reported"
    confidence: float = 0.75
    quote: str = ""


@dataclass
class ContextItem:
    dimension: str
    value: Any
    evidence_type: str
    confidence: float
    source: str
    observed_at: str
    valid_until: Optional[str] = None
    history: list = field(default_factory=list)


@dataclass
class PathwayStep:
    step_id: str
    skill_id: str
    skill_name: str
    importance: str                  # core | prerequisite | recommended
    from_level: int
    to_level: int
    hours: float
    resource: Optional[dict]
    alternatives: list
    start_week: int = 0
    end_week: int = 0
    beyond_timeframe: bool = False
    completion_criteria: str = ""
    reasons: list = field(default_factory=list)
    score: Optional[float] = None
    score_detail: dict = field(default_factory=dict)
    excluded: list = field(default_factory=list)
    independent_sources: int = 0
    pending_sources: list = field(default_factory=list)
    study_note: str = ""
    search_links: list = field(default_factory=list)
    explainers: list = field(default_factory=list)
    creators: list = field(default_factory=list)


@dataclass
class Pathway:
    pathway_id: str
    role_id: str
    role_name: str
    version: int
    steps: list
    total_hours: float
    core_hours: float
    usable_hours: float
    weeks_needed: int
    weeks_available: int
    feasible: bool
    pace_hours_per_week: float
    session_plan: dict
    assumptions: list
    risk_flags: list
    risk_level: int
    confidence: float
    alternatives: list
    deferred_recommended: list
    interactions: list
    facts_used: list
    context_values: dict
    advisory: str = ""

    def to_dict(self):
        return asdict(self)
