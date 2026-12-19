"""Helpers for creating the real Telegram community group link (used by tools/setup_group.py and tested without a network)."""
import json
from pathlib import Path


def find_groups(api):
    """Groups, supergroups and channels the bot has recently been added to or seen messages in."""
    res = api("getUpdates", {"timeout": 0, "allowed_updates": ["message", "my_chat_member", "channel_post"]})
    seen = {}
    for u in res.get("result", []):
        chat = (u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}).get("chat")
        if chat and chat.get("type") in ("group", "supergroup", "channel"):
            seen[chat["id"]] = chat.get("title", str(chat["id"]))
    return [{"id": cid, "title": t} for cid, t in seen.items()]


def bot_is_admin(api, chat_id, bot_id):
    mem = api("getChatMember", {"chat_id": chat_id, "user_id": bot_id}).get("result", {})
    return mem.get("status") in ("administrator", "creator"), mem


def make_invite_link(api, chat_id, name="DomainBridge community"):
    """Create a permanent invite link. Returns (link, error)."""
    r = api("createChatInviteLink", {"chat_id": chat_id, "name": name})
    if r.get("ok"):
        return r["result"]["invite_link"], None
    r2 = api("exportChatInviteLink", {"chat_id": chat_id})
    if r2.get("ok"):
        return r2["result"], None
    return None, r.get("description") or r2.get("description") or "Telegram refused to create a link. Make the bot an admin with 'Invite users via link'."


def write_home(path, domain, link, chat_id):
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    home = data["homes"].setdefault(domain, {"name": "DomainBridge community", "telegram": "", "discord": "", "whatsapp": "", "telegram_chat_id": "", "note": ""})
    home["telegram"], home["telegram_chat_id"] = link, str(chat_id)
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return home


WELCOME = ("Welcome to the DomainBridge community! 🌉\n\nThis is a friendly space for people learning tech skills together.\n"
           "• Be kind and patient: everyone here is a learner.\n• No spam, scams or selling.\n• Never share passwords, PINs or phone numbers.\n"
           "• Share what you tried, what you got stuck on, and what you learned.\n\nEach Monday I'll post a focus for the week.")


GENERAL_TOPICS = [("announcements", "Announcements"), ("introductions", "Introduce yourself"), ("questions", "Questions and help"),
                  ("buddies", "Study buddies"), ("wins", "Wins and progress")]


def forum_status(api, chat_id, bot_id):
    """(is_forum, bot_can_manage_topics)"""
    chat = api("getChat", {"chat_id": chat_id}).get("result", {})
    mem = api("getChatMember", {"chat_id": chat_id, "user_id": bot_id}).get("result", {})
    return bool(chat.get("is_forum")), bool(mem.get("can_manage_topics") or mem.get("status") == "creator")


def create_topics(api, chat_id, domain_labels, existing=None):
    """Create the community topics. `domain_labels` is {domain_id: label}. `existing` maps names already created so reruns do not duplicate.
    Returns ({'general': {key: topic_id}, 'domains': {domain_id: topic_id}}, [errors])."""
    existing = existing or {"general": {}, "domains": {}}
    out, errors = {"general": dict(existing.get("general", {})), "domains": dict(existing.get("domains", {}))}, []

    def make(title):
        r = api("createForumTopic", {"chat_id": chat_id, "name": title[:128]})
        if r.get("ok"):
            return r["result"]["message_thread_id"]
        errors.append(f"{title}: {r.get('description') or r}")
        return None
    for key, title in GENERAL_TOPICS:
        if key not in out["general"] and (tid := make(title)):
            out["general"][key] = tid
    for domain_id, label in domain_labels.items():
        if domain_id not in out["domains"] and (tid := make(label)):
            out["domains"][domain_id] = tid
    return out, errors


def write_topics(path, chat_id, topics):
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    homes = data["homes"]
    allh = homes.setdefault("all", {"name": "DomainBridge community", "telegram": "", "telegram_chat_id": ""})
    allh["telegram_chat_id"] = str(chat_id)
    allh["topics"] = {k: v for k, v in topics["general"].items()}
    allh["telegram_topic_id"] = str(topics["general"].get("announcements", ""))
    for domain_id, tid in topics["domains"].items():
        h = homes.setdefault(domain_id, {"name": "DomainBridge community", "telegram": "", "telegram_chat_id": ""})
        h["telegram_topic_id"] = str(tid)
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
