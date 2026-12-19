"""SQLite storage: sessions, community members and buddy invitations, events. One file, no server, free.
(On hosts with an ephemeral disk the file is lost on restart; swap this class for a free hosted Postgres later.)"""
import json
import sqlite3
import time
from . import config


class Storage:
    def __init__(self, path=None):
        self.path = str(path or config.DB_PATH)
        if self.path != ":memory:":
            import os
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS sessions(key TEXT PRIMARY KEY, channel TEXT, data TEXT, updated REAL);
        CREATE TABLE IF NOT EXISTS members(key TEXT PRIMARY KEY, alias TEXT, domain_id TEXT, role_id TEXT, family TEXT, tz TEXT, time_of_day TEXT,
                                           hours REAL, note TEXT, buddy_opt INTEGER, joined REAL, secret TEXT, tg_chat TEXT);
        CREATE TABLE IF NOT EXISTS profiles(member_key TEXT PRIMARY KEY, data TEXT, updated REAL);
        CREATE TABLE IF NOT EXISTS completed(member_key TEXT, skill_id TEXT, ts REAL, PRIMARY KEY(member_key, skill_id));
        CREATE TABLE IF NOT EXISTS link_codes(code TEXT PRIMARY KEY, member_key TEXT, expires REAL);
        CREATE TABLE IF NOT EXISTS reminders(id INTEGER PRIMARY KEY AUTOINCREMENT, member_key TEXT, due REAL, text TEXT, minutes INTEGER,
                                             status TEXT DEFAULT 'pending', sent_at REAL);
        CREATE INDEX IF NOT EXISTS idx_rem_due ON reminders(status, due);
        CREATE TABLE IF NOT EXISTS invites(id INTEGER PRIMARY KEY AUTOINCREMENT, from_key TEXT, to_key TEXT, status TEXT DEFAULT 'pending', created REAL);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, session_key TEXT, ts REAL, kind TEXT, payload TEXT);
        """)

    # -- sessions
    def save_session(self, key, channel, data):
        self.db.execute("INSERT INTO sessions(key,channel,data,updated) VALUES(?,?,?,?) ON CONFLICT(key) DO UPDATE SET data=excluded.data, updated=excluded.updated",
                        (key, channel, json.dumps(data), time.time()))
        self.db.commit()

    def load_session(self, key):
        r = self.db.execute("SELECT data FROM sessions WHERE key=?", (key,)).fetchone()
        return json.loads(r["data"]) if r else None

    def channel_of(self, key):
        r = self.db.execute("SELECT channel FROM sessions WHERE key=?", (key,)).fetchone()
        return r["channel"] if r else None

    # -- events
    def log(self, session_key, kind, payload=None):
        self.db.execute("INSERT INTO events(session_key,ts,kind,payload) VALUES(?,?,?,?)", (session_key, time.time(), kind, json.dumps(payload or {})))
        self.db.commit()

    def events(self, session_key, kind=None):
        q, a = "SELECT * FROM events WHERE session_key=?", [session_key]
        if kind:
            q, a = q + " AND kind=?", a + [kind]
        return [dict(r) for r in self.db.execute(q + " ORDER BY ts", a)]

    # -- community
    def add_member(self, m):
        self.db.execute("INSERT INTO members(key,alias,domain_id,role_id,family,tz,time_of_day,hours,note,buddy_opt,joined,secret) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (m["key"], m["alias"], m["domain_id"], m["role_id"], m["family"], m["tz"], m["time_of_day"], m["hours"], m.get("note", ""), int(m["buddy_opt"]), time.time(), m["secret"]))
        self.db.commit()

    def update_member(self, key, **fields):
        for k, v in fields.items():
            self.db.execute(f"UPDATE members SET {k}=? WHERE key=?", (v, key))
        self.db.commit()

    def get_member(self, key):
        r = self.db.execute("SELECT * FROM members WHERE key=?", (key,)).fetchone()
        return dict(r) if r else None

    def delete_member(self, key):
        self.clear_member_data(key)
        self.db.execute("DELETE FROM members WHERE key=?", (key,))
        self.db.execute("DELETE FROM invites WHERE from_key=? OR to_key=?", (key, key))
        self.db.commit()

    def members_in(self, domain_id):
        return [dict(r) for r in self.db.execute("SELECT * FROM members WHERE domain_id=?", (domain_id,))]

    def member_count(self, domain_id=None):
        q, a = "SELECT COUNT(*) c FROM members", []
        if domain_id:
            q, a = q + " WHERE domain_id=?", [domain_id]
        return self.db.execute(q, a).fetchone()["c"]

    def add_invite(self, from_key, to_key):
        if self.db.execute("SELECT 1 FROM invites WHERE from_key=? AND to_key=? AND status='pending'", (from_key, to_key)).fetchone():
            return None
        cur = self.db.execute("INSERT INTO invites(from_key,to_key,created) VALUES(?,?,?)", (from_key, to_key, time.time()))
        self.db.commit()
        return cur.lastrowid

    def invites_for(self, to_key, status="pending"):
        return [dict(r) for r in self.db.execute("SELECT * FROM invites WHERE to_key=? AND status=?", (to_key, status))]

    def invites_from(self, from_key):
        return [dict(r) for r in self.db.execute("SELECT * FROM invites WHERE from_key=? AND status IN ('pending','accepted')", (from_key,))]

    def get_invite(self, iid):
        r = self.db.execute("SELECT * FROM invites WHERE id=?", (iid,)).fetchone()
        return dict(r) if r else None

    def set_invite(self, iid, status):
        self.db.execute("UPDATE invites SET status=? WHERE id=?", (status, iid))
        self.db.commit()

    def accepted_buddies(self, key):
        rows = self.db.execute("SELECT from_key, to_key FROM invites WHERE status='accepted' AND (from_key=? OR to_key=?)", (key, key))
        return [r["to_key"] if r["from_key"] == key else r["from_key"] for r in rows]

    # -- telegram linking
    def new_link_code(self, member_key, minutes):
        import random
        code = "".join(random.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
        self.db.execute("DELETE FROM link_codes WHERE member_key=?", (member_key,))
        self.db.execute("INSERT INTO link_codes(code,member_key,expires) VALUES(?,?,?)", (code, member_key, time.time() + minutes * 60))
        self.db.commit()
        return code

    def consume_link_code(self, code, chat_id):
        r = self.db.execute("SELECT member_key, expires FROM link_codes WHERE code=?", (code.upper(),)).fetchone()
        if not r or r["expires"] < time.time():
            return None
        self.db.execute("DELETE FROM link_codes WHERE code=?", (code.upper(),))
        self.db.execute("UPDATE members SET tg_chat=NULL WHERE tg_chat=?", (str(chat_id),))
        self.update_member(r["member_key"], tg_chat=str(chat_id))
        return self.get_member(r["member_key"])

    def member_by_chat(self, chat_id):
        r = self.db.execute("SELECT * FROM members WHERE tg_chat=?", (str(chat_id),)).fetchone()
        return dict(r) if r else None

    # -- reminders (keyed by community member)
    def add_reminders(self, member_key, items):
        """items: [{"due": epoch, "text": str, "minutes": int}]. Replaces the member's future pending reminders."""
        self.db.execute("DELETE FROM reminders WHERE member_key=? AND status='pending' AND due>?", (member_key, time.time()))
        self.db.executemany("INSERT INTO reminders(member_key,due,text,minutes) VALUES(?,?,?,?)", [(member_key, i["due"], i["text"], i.get("minutes", 0)) for i in items])
        self.db.commit()

    def due_reminders(self, now=None):
        return [dict(r) for r in self.db.execute("SELECT * FROM reminders WHERE status='pending' AND due<=? ORDER BY due", (now or time.time(),))]

    def get_reminder(self, rid):
        r = self.db.execute("SELECT * FROM reminders WHERE id=?", (rid,)).fetchone()
        return dict(r) if r else None

    def set_reminder(self, rid, status, sent_at=None, due=None):
        if due is not None:
            self.db.execute("UPDATE reminders SET status=?, due=? WHERE id=?", (status, due, rid))
        elif sent_at is not None:
            self.db.execute("UPDATE reminders SET status=?, sent_at=? WHERE id=?", (status, sent_at, rid))
        else:
            self.db.execute("UPDATE reminders SET status=? WHERE id=?", (status, rid))
        self.db.commit()

    def sent_unanswered(self, older_than_s, now=None):
        return [dict(r) for r in self.db.execute("SELECT * FROM reminders WHERE status='sent' AND sent_at<=?", ((now or time.time()) - older_than_s,))]

    def pending_count(self, member_key):
        return self.db.execute("SELECT COUNT(*) c FROM reminders WHERE member_key=? AND status='pending'", (member_key,)).fetchone()["c"]

    def recent_outcomes(self, member_key, n=5):
        return [r["status"] for r in self.db.execute("SELECT status FROM reminders WHERE member_key=? AND status IN ('done','missed','skipped') ORDER BY due DESC LIMIT ?", (member_key, n))]

    def members_with_outcomes(self, since):
        return [r["member_key"] for r in self.db.execute("SELECT DISTINCT member_key FROM reminders WHERE status IN ('missed','skipped') AND due>=?", (since,))]

    def event_exists(self, key, kind, marker):
        return any(json.loads(e["payload"]).get("marker") == marker for e in self.events(key, kind))

    # -- saved plan and progress (for signed-in members)
    def save_profile(self, key, data):
        self.db.execute("INSERT INTO profiles(member_key,data,updated) VALUES(?,?,?) ON CONFLICT(member_key) DO UPDATE SET data=excluded.data, updated=excluded.updated", (key, json.dumps(data), time.time()))
        self.db.commit()

    def load_profile(self, key):
        r = self.db.execute("SELECT data FROM profiles WHERE member_key=?", (key,)).fetchone()
        return json.loads(r["data"]) if r else None

    def complete_skill(self, key, skill_id):
        self.db.execute("INSERT OR REPLACE INTO completed(member_key,skill_id,ts) VALUES(?,?,?)", (key, skill_id, time.time()))
        self.db.commit()

    def completed_skills(self, key):
        return {r["skill_id"] for r in self.db.execute("SELECT skill_id FROM completed WHERE member_key=?", (key,))}

    def clear_member_data(self, key):
        for t in ("profiles", "completed"):
            self.db.execute(f"DELETE FROM {t} WHERE member_key=?", (key,))
        self.db.execute("DELETE FROM reminders WHERE member_key=?", (key,))
        self.db.execute("DELETE FROM events WHERE session_key=?", (key,))
        self.db.commit()
