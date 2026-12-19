"""Domain service: curated knowledge packs (one JSON file per domain), role matching,
provenance grouping. A DomainRegistry loads every pack in data/packs/."""
import difflib
import json
import re
from pathlib import Path
from . import config
from .schemas import Source, DomainFact, Skill, Resource, Role


class DomainPack:
    def __init__(self, path):
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        self.domain_id = raw["domain_id"]
        self.name = raw["name"]
        self.review_status = raw.get("review_status", "")
        self.sources = {s["source_id"]: Source(**s) for s in raw["sources"]}
        self.facts = {f["fact_id"]: DomainFact(**f) for f in raw["facts"]}
        self.skills = {s["skill_id"]: Skill(**s) for s in raw["skills"]}
        self.roles = {r["role_id"]: Role(**r) for r in raw["roles"]}
        self.resources = [Resource(**r) for r in raw["resources"]]
        self.creators = raw.get("creators", {})        # {skill_id: [{name, platform, handle, url, note}]} curated by a reviewer
        self.label = raw.get("label", self.name)
        self.reviewed = all(f.reviewed for f in self.facts.values())

    def resources_for(self, skill_id):
        return [r for r in self.resources if r.skill_id == skill_id]

    def facts_for_requirement(self, req):
        return [self.facts[i] for i in req["fact_ids"] if i in self.facts]

    def support(self, facts):
        """Provenance grouping (blueprint 7.2): independent support = distinct dependency groups
        among VALID sources. Pending/invalid sources are listed but never counted."""
        groups, pending = set(), []
        for f in facts:
            for sid in f.source_ids:
                s = self.sources.get(sid)
                if not s:
                    continue
                if s.status == "valid":
                    groups.add(s.dependency_group)
                else:
                    pending.append(f"{s.title} ({s.status})")
        return len(groups), sorted(set(pending))


class DomainRegistry:
    def __init__(self, directory=None):
        self.packs = {}
        for p in sorted(Path(directory or config.PACKS_DIR).glob("*.json")):
            pack = DomainPack(p)
            self.packs[pack.domain_id] = pack
        self.role_index = {rid: pack for pack in self.packs.values() for rid in pack.roles}

    def pack_for_role(self, role_id):
        return self.role_index[role_id]

    def role(self, role_id):
        return self.role_index[role_id].roles[role_id]

    def all_roles(self):
        return [r for pack in self.packs.values() for r in pack.roles.values()]

    def match_roles(self, text):
        """Return role_ids tied for the longest matching alias (whole-word match).
        One id = clear goal; several = ambiguous (the app asks); none = no match."""
        t = text.lower()
        best, best_len = [], 0
        for role in self.all_roles():
            for alias in role.aliases + [role.name.lower()]:
                if re.search(r"(?<![a-z0-9])" + re.escape(alias.lower()) + r"(?![a-z0-9])", t):
                    if len(alias) > best_len:
                        best, best_len = [role.role_id], len(alias)
                    elif len(alias) == best_len and role.role_id not in best:
                        best.append(role.role_id)
        return best

    def match_all(self, text):
        """Every role whose alias appears as a whole word, strongest (longest alias) first."""
        t, hits = text.lower(), {}
        for role in self.all_roles():
            for alias in role.aliases + [role.name.lower()]:
                if re.search(r"(?<![a-z0-9])" + re.escape(alias.lower()) + r"(?![a-z0-9])", t):
                    hits[role.role_id] = max(hits.get(role.role_id, 0), len(alias))
        return [r for r, _ in sorted(hits.items(), key=lambda kv: -kv[1])]

    def fuzzy_roles(self, text, cutoff=0.86):
        """Spelling and wording variations: 'data analysts', 'front-end dev', 'cyber-security'."""
        words = re.findall(r"[a-z0-9]+", text.lower().replace("-", " ").replace("/", " "))
        grams = {" ".join(words[i:i + n]) for n in (1, 2, 3, 4) for i in range(len(words) - n + 1)}
        hits = {}
        for role in self.all_roles():
            for alias in role.aliases + [role.name.lower()]:
                a = alias.lower().replace("-", " ")
                if len(a) < 5:
                    continue
                for g in grams:
                    if abs(len(g) - len(a)) <= 4 and difflib.SequenceMatcher(None, g, a).ratio() >= cutoff:
                        hits[role.role_id] = max(hits.get(role.role_id, 0), len(a))
        return [r for r, _ in sorted(hits.items(), key=lambda kv: -kv[1])]

    def family_roles(self):
        """One representative role per family, for 'here are the paths I can guide'."""
        seen, out = set(), []
        for r in self.all_roles():
            fam = r.family or r.role_id
            if fam not in seen:
                seen.add(fam)
                out.append(r)
        return out
