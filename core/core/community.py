"""Community: (1) a curated directory of real, free communities matched to the learner's domain and country,
(2) the DomainBridge community: opt-in membership, a home group per domain, and study-buddy matching.

Privacy by design: membership is opt-in, only an alias, goal, weekly hours and time-of-day are visible to others,
phone numbers are never stored or shown, and a chat handle is shared only if the learner says yes."""
import hashlib
import hmac
import json
import os
import re
from . import config

TOD_ORDER = ["morning", "afternoon", "evening"]


def clean_alias(text):
    a = re.sub(r"[^A-Za-z0-9 _\-]", "", text or "").strip()[:24]
    return a if len(a) >= 2 else None


class Community:
    def __init__(self, registry, storage=None, path=None):
        data = json.loads(open(path or config.COMMUNITY_PATH, encoding="utf-8").read())
        self.homes, self.directory = data["homes"], data["directory"]
        self.registry, self.storage = registry, storage

    # -- directory --------------------------------------------------------------
    def home_for(self, domain_id):
        """The group link for a domain (its own, else the shared one) plus a deep link to the domain's topic when the group uses Topics."""
        own, shared = self.homes.get(domain_id) or {}, self.homes.get("all") or {}
        pick = lambda h: h.get("telegram") or h.get("discord") or h.get("whatsapp")
        link = pick(own) or pick(shared)
        chat = own.get("telegram_chat_id") or shared.get("telegram_chat_id")
        topic = own.get("telegram_topic_id")
        topic_link = f"https://t.me/c/{str(chat)[4:]}/{topic}" if (topic and chat and str(chat).startswith("-100")) else None
        return {"link": link or None, "topic_link": topic_link, "members": self.storage.member_count(domain_id) if self.storage else 0}

    def recommend(self, domain_id, country=None, limit=4):
        scored = []
        for c in self.directory:
            if not c["free"]:
                continue
            if domain_id in c["domains"]:
                score = 1.0
            elif "all" in c["domains"]:
                score = 0.5
            else:
                continue
            if country and c["region"] == country:
                score += 0.6
            elif c["region"] not in ("global", country):
                continue                              # a local group for another country is not useful
            if c["level"] == "beginner":
                score += 0.2
            if not c.get("url"):
                continue                              # placeholders are never shown to learners until a real link is added
            score += 0.4 / max(1, len([d for d in c["domains"] if d != "all"]))      # topic-specific groups beat general ones
            scored.append((score, c))
        scored.sort(key=lambda x: (-x[0], x[1]["name"]))
        return [c for _, c in scored[:limit]]

    # -- membership (nickname + PIN; no email, no phone number) ------------------------------
    @staticmethod
    def _hash(pin, salt=None):
        salt = salt or os.urandom(8).hex()
        return salt + ":" + hashlib.sha256((salt + pin).encode()).hexdigest()

    @staticmethod
    def _check(pin, secret):
        salt = secret.split(":", 1)[0]
        return hmac.compare_digest(Community._hash(pin, salt), secret)

    @staticmethod
    def key_for(alias):
        return "m:" + alias.lower()

    def member(self, key):
        return self.storage.get_member(key) if (self.storage and key) else None

    def alias_taken(self, alias):
        return self.member(self.key_for(alias)) is not None

    def join(self, alias, pin, role_id, prefs, hours, note=""):
        """Create a member. Returns the member, or None if the nickname is taken."""
        if self.alias_taken(alias):
            return None
        role = self.registry.role(role_id)
        pack = self.registry.pack_for_role(role_id)
        m = {"key": self.key_for(alias), "alias": alias, "domain_id": pack.domain_id, "role_id": role_id, "family": role.family or role_id,
             "tz": prefs.get("tz", config.DEFAULT_TZ), "time_of_day": prefs.get("time_of_day") or "evening", "hours": float(hours or 6),
             "note": (note or "")[:60], "buddy_opt": True, "secret": self._hash(pin)}
        self.storage.add_member(m)
        return m

    def sign_in(self, alias, pin):
        m = self.member(self.key_for(alias))
        return m if m and self._check(pin, m["secret"]) else None

    def refresh(self, key, role_id, prefs, hours):
        """Keep a returning member's goal and schedule current."""
        role, pack = self.registry.role(role_id), self.registry.pack_for_role(role_id)
        self.storage.update_member(key, domain_id=pack.domain_id, role_id=role_id, family=role.family or role_id,
                                   time_of_day=prefs.get("time_of_day") or "evening", hours=float(hours or 6))

    def link_code(self, key):
        return self.storage.new_link_code(key, config.LINK_CODE_MINUTES)

    def link(self, code, chat_id):
        return self.storage.consume_link_code(code, chat_id)

    def unlink(self, key):
        self.storage.update_member(key, tg_chat=None)

    def leave(self, key):
        self.storage.delete_member(key)

    # -- study buddies ----------------------------------------------------------
    @staticmethod
    def _score(a, b):
        s = 0.0
        s += 0.3 if a["tz"] == b["tz"] else 0.0
        d = abs(TOD_ORDER.index(a["time_of_day"]) - TOD_ORDER.index(b["time_of_day"])) if a["time_of_day"] in TOD_ORDER and b["time_of_day"] in TOD_ORDER else 2
        s += {0: 0.3, 1: 0.15}.get(d, 0.0)
        s += 0.3 * max(0.0, 1 - abs(a["hours"] - b["hours"]) / 6)
        s += 0.1 if a["role_id"] == b["role_id"] else 0.0
        return s

    def buddy_candidates(self, key, limit=3):
        me = self.member(key)
        if not me or not me["buddy_opt"]:
            return []
        pending = {r["to_key"] for r in self.storage.invites_from(key)} | set(self.storage.accepted_buddies(key))
        pool = [m for m in self.storage.members_in(me["domain_id"]) if m["key"] != key and m["buddy_opt"] and m["family"] == me["family"] and m["key"] not in pending]
        ranked = sorted(((self._score(me, m), m) for m in pool), key=lambda x: -x[0])
        return [dict(m, score=round(sc, 2)) for sc, m in ranked[:limit] if sc >= 0.35]

    def invite(self, from_key, to_key):
        return self.storage.add_invite(from_key, to_key)

    def inbox(self, key):
        out = []
        for inv in self.storage.invites_for(key):
            frm = self.member(inv["from_key"])
            if frm:
                out.append({"id": inv["id"], "from": frm})
        return out

    def respond(self, invite_id, accept):
        """Return (invite, from_member, to_member) so both sides can be told."""
        inv = self.storage.get_invite(invite_id)
        if not inv or inv["status"] != "pending":
            return None
        self.storage.set_invite(invite_id, "accepted" if accept else "declined")
        return inv, self.member(inv["from_key"]), self.member(inv["to_key"])

    @staticmethod
    def describe(m):
        tod = {"morning": "mornings", "afternoon": "afternoons", "evening": "evenings"}.get(m["time_of_day"], "")
        return f"{m['alias']}: aiming for {m['family'].replace('_', ' ')}, about {m['hours']:g} h/week, studies in the {tod}"

    # -- weekly prompt for the home group (posted by the coach on Mondays) --------
    def weekly_prompt(self, pack):
        roles = list(pack.roles.values())
        skill = pack.skills[roles[0].requirements[0]["skill_id"]] if roles and roles[0].requirements else None
        if not skill:
            return "New week, new goal: share one thing you learned last week."
        return (f"🗓 New week! Focus skill: {skill.name}. Goal to aim for: {skill.completion_criteria} "
                "Share what you tried, what you got stuck on, and one thing you learned.")
