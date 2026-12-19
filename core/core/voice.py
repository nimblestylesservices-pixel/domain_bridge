"""Voice: speech-to-text with Groq Whisper (free plan), text-to-speech with edge-tts (free, unofficial).
Both fail soft: if a service is unavailable the conversation simply continues in text."""
import asyncio
import json
import mimetypes
import uuid
import urllib.error
import urllib.request
from . import config
from .llm_router import LLMRouter, http_error_message


def _multipart(fields, files):
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for k, (fn, data, ctype) in files.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{fn}"\r\nContent-Type: {ctype}\r\n\r\n'.encode() + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


HINTS = {
    401: "The Groq key was rejected. Re-copy it from console.groq.com (no spaces or quotes) and restart the app.",
    403: "Groq refused the request. If the message says 'error code: 1010' Groq's firewall blocked it (turn off any VPN or proxy, or try another network). Otherwise the project may not be allowed to use the speech model: check the project's model permissions and limits in the Groq console, or set STT_MODEL=whisper-large-v3 in .env.",
    404: "The speech model name was not found. Set STT_MODEL=whisper-large-v3-turbo or whisper-large-v3 in .env.",
    429: "You've hit Groq's free rate limit for speech. Wait a minute and try again.",
}


def transcribe_ex(audio, filename="voice.ogg", language="en", router=None, post=None):
    """Return (text, error). `error` is a plain-language reason when text is None."""
    router = router or LLMRouter()
    key = router.keys.get("groq")
    if not key:
        return None, "GROQ_API_KEY is not set. Add it to .env and restart the app."
    if not audio:
        return None, "No audio was received."
    if router._today()["by"].get("groq:stt", 0) >= config.STT_DAILY_LIMIT:
        return None, "The free daily voice limit has been reached. Try again tomorrow."
    body, ctype = _multipart({"model": config.STT_MODEL, "response_format": "json", **({"language": language} if language else {})},
                             {"file": (filename, audio, mimetypes.guess_type(filename)[0] or "audio/ogg")})
    try:
        if post:
            data = post(body, ctype)
        else:
            req = urllib.request.Request(config.BASE_URLS["groq"] + "/audio/transcriptions", data=body, method="POST",
                                         headers={"Authorization": f"Bearer {key}", "Content-Type": ctype, "User-Agent": config.USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read().decode("utf-8"))
        router._count("groq:stt")
        text = (data.get("text") or "").strip()
        return (text, None) if text else (None, "I couldn't hear any speech in that recording. Try again closer to the microphone.")
    except urllib.error.HTTPError as e:
        return None, f"Groq returned {e.code}: {http_error_message(e)}. " + HINTS.get(e.code, "")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, f"Could not reach Groq ({type(e).__name__}). Check your internet connection."


def transcribe(audio, filename="voice.ogg", language="en", router=None, post=None):
    return transcribe_ex(audio, filename, language, router, post)[0]


def synthesize(text, voice=None):
    """Return (audio_bytes, 'audio/mpeg', 'mp3') or None. English voices only."""
    try:
        import edge_tts
    except ImportError:
        return None
    text = (text or "").strip()[:config.TTS_MAX_CHARS]
    if not text:
        return None

    async def run(v):
        buf = b""
        async for chunk in edge_tts.Communicate(text, v).stream():
            if chunk["type"] == "audio":
                buf += chunk["data"]
        return buf
    for v in (voice or config.TTS_VOICE, config.TTS_FALLBACK_VOICE):
        try:
            try:
                asyncio.get_running_loop()
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor(1) as ex:
                    data = ex.submit(lambda: asyncio.run(run(v))).result(timeout=40)
            except RuntimeError:
                data = asyncio.run(run(v))
            if data:
                return data, "audio/mpeg", "mp3"
        except Exception:
            continue
    return None


def speak_button_html(text, label="🔊"):
    """Browser speech (free, no quota): a small icon button that reads text aloud.
    The text is HTML-escaped into a data attribute and never placed inside script code, so titles or model output containing quotes or tags cannot inject code."""
    import html
    safe = html.escape(text[:config.TTS_MAX_CHARS], quote=True)
    return (f'<button title="Read aloud" data-t="{safe}" '
            'onclick="const u=new SpeechSynthesisUtterance(this.dataset.t);u.lang=\'en-NG\';speechSynthesis.cancel();speechSynthesis.speak(u)" '
            f'style="padding:2px 10px;border-radius:14px;border:1px solid #999;background:transparent;cursor:pointer;font-size:16px">{label}</button>')
