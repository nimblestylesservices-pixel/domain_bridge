"""Setup check: proves each key and service works, with the provider's real error message and a fix when it doesn't.
Used by `python check_setup.py` and by the web app's 'Setup check' panel."""
import io
import json
import struct
import wave
from dataclasses import dataclass
from pathlib import Path
from . import config, voice
from .llm_router import LLMRouter, http_error_message
from .packcheck import validate_pack

PASS, FAIL, WARN, SKIP = "pass", "fail", "warn", "skip"
ICON = {PASS: "✅", FAIL: "❌", WARN: "⚠️", SKIP: "➖"}


@dataclass
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""


def silent_wav(seconds=1, rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(struct.pack("<h", 0) * rate * seconds)
    return buf.getvalue()


def check_groq(router=None):
    router = router or LLMRouter()
    if not router.keys.get("groq"):
        return Check("Groq language model", SKIP, "GROQ_API_KEY is not set.", "Add GROQ_API_KEY to .env (free at console.groq.com). The app still works in rule-based mode.")
    # Reasoning-capable models (notably GPT-OSS) consume completion tokens for
    # internal reasoning too; five tokens can leave no user-visible answer and
    # make a healthy endpoint look disconnected. Keep the probe tiny but allow
    # enough room for both reasoning and the one-word response.
    out = router.chat("Reply with the single word OK.", "ping", use_cache=False, max_tokens=128, temperature=0)
    models = ", ".join(m for _, m in router.chain)
    if out:
        return Check("Groq language model", PASS, f"Answered using {router.last_endpoint}. Models in use: {models}. Today: {router.used_today()}/{router.budget} calls used.")
    detail = "\n".join(router.errors.values()) or router.last_error or "No model answered (daily budget reached or no model configured)."
    if router.available_models is not None:
        detail += f"\nModels your key can see: {', '.join(router.available_models) or 'none'}"
    fix = "Check the key, and that the model ids in GROQ_MODELS exist in your Groq console (model names change)."
    if "1010" in detail or ("403" in detail and "Forbidden" in detail):
        fix = ("Groq's firewall blocked the request. This version sends a proper User-Agent, so restart the app and run the check again. "
               "If it still says 403, turn off any VPN or proxy or try another network, and confirm the key at console.groq.com.")
    return Check("Groq language model", FAIL, detail, fix)


def check_whisper(router=None, post=None):
    router = router or LLMRouter()
    if not router.keys.get("groq"):
        return Check("Voice input (Groq Whisper)", SKIP, "GROQ_API_KEY is not set.", "Voice input needs the Groq key.")
    text, err = voice.transcribe_ex(silent_wav(), "check.wav", router=router, post=post)
    if err and "couldn't hear any speech" in err:
        return Check("Voice input (Groq Whisper)", PASS, f"Groq accepted the audio with model {config.STT_MODEL}.")
    if text:
        return Check("Voice input (Groq Whisper)", PASS, f"Groq transcribed audio with model {config.STT_MODEL}.")
    return Check("Voice input (Groq Whisper)", FAIL, err or "Unknown error.", "See the hint in the message; also check STT_MODEL in .env.")


def check_tts():
    try:
        import edge_tts  # noqa: F401
    except ImportError:
        return Check("Voice replies (edge-tts)", SKIP, "The edge-tts package is not installed.", "pip install edge-tts. Without it the app uses the browser's built-in voice (the 🔊 button).")
    got = voice.synthesize("DomainBridge voice check.")
    return Check("Voice replies (edge-tts)", PASS, f"Generated {len(got[0])} bytes of speech with voice {config.TTS_VOICE}.") if got else \
        Check("Voice replies (edge-tts)", WARN, "Could not generate speech (no internet, or the voice name is not available).", "Set TTS_VOICE=en-US-AriaNeural in .env, or use the browser 🔊 button.")


def check_youtube(client=None):
    if not config.YOUTUBE_API_KEY and client is None:
        return Check("YouTube live videos", SKIP, "YOUTUBE_API_KEY is not set.", "Add a YouTube Data API v3 key to .env. Without it the app shows search links instead of direct videos.")
    from .live_resources import YouTubeClient
    import tempfile
    client = client or YouTubeClient(config.YOUTUBE_API_KEY, cache_path=Path(tempfile.mkdtemp()) / "c.json")
    try:
        items = client.search_videos("python tutorial for beginners", "medium", max_results=1)
    except Exception as e:
        msg = http_error_message(e) if hasattr(e, "read") else f"{type(e).__name__}: {e}"
        return Check("YouTube live videos", FAIL, msg, "In Google Cloud: enable 'YouTube Data API v3' for the project that owns this key, and check the key's restrictions.")
    return Check("YouTube live videos", PASS, f"Found a real video: {items[0]['title'][:60]!r}.") if items else Check("YouTube live videos", WARN, "The search worked but returned nothing.", "Try again later.")


def check_telegram(api=None):
    if not config.TELEGRAM_BOT_TOKEN and api is None:
        return [Check("Telegram bot", SKIP, "TELEGRAM_BOT_TOKEN is not set.", "Create a bot with @BotFather and add the token to .env. The web app works without it.")]
    from channels.telegram import TelegramSender
    tg = TelegramSender(config.TELEGRAM_BOT_TOKEN, api=api)
    me = tg.api("getMe")
    if not me.get("ok"):
        return [Check("Telegram bot", FAIL, str(me.get("description") or me.get("error") or me), "Re-copy the token from @BotFather (format 123456:ABC...).")]
    bot = me["result"]
    checks = [Check("Telegram bot", PASS, f"Connected as @{bot['username']}." + ("" if config.TELEGRAM_BOT_USERNAME else " Set TELEGRAM_BOT_USERNAME in .env so members see the right name."))]
    wh = tg.api("getWebhookInfo").get("result", {})
    if wh.get("url"):
        checks.append(Check("Telegram webhook", WARN, f"A webhook is set ({wh['url']}), which blocks polling.", "Run: python tools/setup_group.py --delete-webhook"))
    try:
        homes = json.loads(open(config.COMMUNITY_PATH, encoding="utf-8").read())["homes"]
    except Exception as e:
        return checks + [Check("Community groups", FAIL, f"Could not read data/community.json: {e}")]
    configured = {d: h for d, h in homes.items() if h.get("telegram") or h.get("telegram_chat_id")}
    if not configured:
        return checks + [Check("Community group", WARN, "No home group is set up yet, so 'Join the community' has no group to send people to.", "Follow docs/TELEGRAM_COMMUNITY_SETUP.md, then run: python tools/setup_group.py")]
    for d, h in configured.items():
        link, cid = h.get("telegram"), h.get("telegram_chat_id")
        if link and not link.startswith("https://t.me/"):
            checks.append(Check(f"Group link ({d})", FAIL, f"'{link}' is not a Telegram invite link.", "It should look like https://t.me/+AbCdEf..."))
            continue
        if cid:
            chat = tg.api("getChat", {"chat_id": cid})
            if not chat.get("ok"):
                checks.append(Check(f"Group ({d})", FAIL, str(chat.get("description") or chat), "Add the bot to the group, then run: python tools/setup_group.py"))
                continue
            mem = tg.api("getChatMember", {"chat_id": cid, "user_id": bot["id"]}).get("result", {})
            ok = mem.get("status") in ("administrator", "creator")
            if chat["result"].get("is_forum") and not h.get("telegram_topic_id") and not (homes.get("all") or {}).get("topics"):
                checks.append(Check(f"Topics ({d})", WARN, "The group uses Topics but DomainBridge hasn't created or saved any.", "Run: python tools/setup_group.py (the bot needs the 'Manage topics' admin right)."))
            checks.append(Check(f"Group ({d})", PASS if ok else WARN, f"'{chat['result'].get('title', cid)}' found; bot is {mem.get('status', 'unknown')}." + (" Link: " + link if link else ""),
                                "" if ok else "Make the bot an admin (group settings > Administrators) so it can post the weekly prompt and create invite links."))
        else:
            checks.append(Check(f"Group ({d})", WARN, "Invite link is set but no chat id, so the weekly prompt cannot be posted.", "Run: python tools/setup_group.py"))
    return checks


def check_agents():
    import importlib.util
    if importlib.util.find_spec("langgraph") is None:
        return Check("Agents (LangGraph)", WARN, "langgraph is not installed; the built-in runner is used.", "pip install langgraph")
    from .agents import PlanningAgents
    from .llm import RulesProvider
    return Check("Agents (LangGraph)", PASS, "LangGraph graph compiled.") if PlanningAgents(RulesProvider(), use_langgraph=True).graph else Check("Agents (LangGraph)", WARN, "LangGraph is installed but the graph did not compile.")


def check_data():
    probs = []
    for f in sorted(Path(config.PACKS_DIR).glob("*.json")):
        probs += [f"{f.name}: {p}" for p in validate_pack(json.loads(f.read_text()))]
    return Check("Domain packs", PASS if not probs else FAIL, f"{len(list(Path(config.PACKS_DIR).glob('*.json')))} packs valid." if not probs else "; ".join(probs[:3]), "" if not probs else "Fix the pack files listed.")


def check_storage():
    try:
        from .storage import Storage
        st = Storage()
        st.log("setup-check", "ping", {})
        return Check("Database", PASS, f"Writable at {config.DB_PATH}.")
    except Exception as e:
        return Check("Database", FAIL, f"{type(e).__name__}: {e}", "Check that the runs/ folder is writable.")


def run_checks(router=None, telegram_api=None, youtube_client=None, post=None, include_slow=True):
    checks = [check_groq(router), check_whisper(router, post)]
    if include_slow:
        checks.append(check_tts())
    checks.append(check_youtube(youtube_client))
    checks += check_telegram(telegram_api)
    checks += [check_agents(), check_data(), check_storage()]
    return checks


def render(checks):
    lines = []
    for c in checks:
        lines.append(f"{ICON[c.status]} {c.name}: {c.detail}")
        if c.fix and c.status != PASS:
            lines.append(f"      Fix: {c.fix}")
    n_fail = sum(1 for c in checks if c.status == FAIL)
    lines.append(f"\n{sum(1 for c in checks if c.status == PASS)} passed, {n_fail} failed, {sum(1 for c in checks if c.status == WARN)} warnings, {sum(1 for c in checks if c.status == SKIP)} skipped (optional).")
    return "\n".join(lines)
