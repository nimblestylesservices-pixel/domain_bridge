"""Scheduled notifications for linked community members (free, through the Telegram companion):
  1. session reminders that are due, with Done / Snooze / Skip buttons
  2. unanswered reminders become 'missed'
  3. a gentle nudge after several missed sessions, pointing back to the weekly check-in
  4. the weekly prompt in each community home group
Deterministic: uses no model calls. `send(chat_id, reply) -> bool` is supplied by the Telegram companion."""
import time
from datetime import datetime, timezone
from . import config
from .engine import Choice, Reply


def tick(engine, send, now=None):
    st, now = engine.storage, now or time.time()
    stats = {"sent": 0, "missed": 0, "nudges": 0, "weekly": 0}

    for r in st.due_reminders(now):
        m = engine.community.member(r["member_key"])
        chat = m and m.get("tg_chat")
        rid = r["id"]
        reply = Reply(messages=[r["text"]], choices=[Choice(f"rem:done:{rid}", "Done ✅"), Choice(f"rem:snooze:{rid}", "Snooze 10 min"), Choice(f"rem:skip:{rid}", "Skip")])
        if chat and send(chat, reply):
            st.set_reminder(rid, "sent", sent_at=now)
            stats["sent"] += 1
        else:
            st.set_reminder(rid, "failed")

    for r in st.sent_unanswered(config.MISSED_AFTER_HOURS * 3600, now):
        st.set_reminder(r["id"], "missed")
        st.log(r["member_key"], "missed", {"minutes": r["minutes"]})
        stats["missed"] += 1

    for key in st.members_with_outcomes(now - 7 * 86400):
        recent = st.recent_outcomes(key, 5)
        m = engine.community.member(key)
        if not (m and m.get("tg_chat") and len(recent) >= 3 and sum(1 for x in recent if x != "done") >= 3):
            continue
        last = max([e["ts"] for e in st.events(key, "nudge")] or [0])
        if now - last < 3 * 86400:
            continue
        text = ("I noticed the last few sessions didn't happen. That's normal, and it doesn't mean you're failing. "
                "Open DomainBridge and do the weekly check-in: I can make your plan lighter. A study buddy from the community also helps.")
        if send(m["tg_chat"], Reply(messages=[text])):
            st.log(key, "nudge", {})
            stats["nudges"] += 1

    day = datetime.fromtimestamp(now, timezone.utc)
    if day.weekday() == 0:
        marker = day.strftime("%Y-%m-%d")
        homes = engine.community.homes
        shared = homes.get("all") or {}
        for domain_id, home in homes.items():
            chat_id = home.get("telegram_chat_id") or shared.get("telegram_chat_id")
            topic = int(home["telegram_topic_id"]) if str(home.get("telegram_topic_id") or "").isdigit() else 0
            if not chat_id or st.event_exists(f"community:{domain_id}", "weekly", marker):
                continue
            if domain_id == "all":
                text = ("🗓 New week, new momentum! Open your domain's topic, say what you'll work on this week, and ask for help when you're stuck. "
                        "Use the DomainBridge app to log your study time and find a study buddy.")
            else:
                pack = engine.registry.packs.get(domain_id)
                if not pack or not (topic or home.get("telegram_chat_id")):
                    continue                                   # a shared group without a topic for this domain: don't flood General
                text = engine.community.weekly_prompt(pack)
            if send(chat_id, Reply(messages=[text], thread_id=topic)):
                st.log(f"community:{domain_id}", "weekly", {"marker": marker})
                stats["weekly"] += 1
    return stats
