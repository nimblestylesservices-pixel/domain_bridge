"""Central configuration. Every tunable number in the MVP lives here so it can be
reviewed, calibrated, and reported (blueprint: 'heuristics, not validated formulas')."""
import os
from pathlib import Path

try:  # optional: load .env if python-dotenv is installed
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
PACKS_DIR = ROOT / "data" / "packs"
YT_CACHE_PATH = ROOT / "runs" / "youtube_cache.json"
AUDIT_PATH = ROOT / "runs" / "audit.jsonl"

# --- LLM provider (rules = no API key needed; groq = LLM-assisted extraction) ---
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "llm").lower()      # "llm" uses a model only when a key exists; "rules" never calls one
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")

# --- Planning ---
WEEKS_PER_MONTH = 4.33
UTILISATION = 0.85            # only 85% of stated study hours are planned (buffer for real life)
STUDY_DAYS_PER_WEEK = 5
MAX_LESSONS_PER_DAY = 10
SESSION_MINUTES = {"short": 15, "medium": 45, "long": 90}

# Assumed values when a context dimension is unknown (always reported as assumptions)
DEFAULTS = {
    "hours_per_week": 6,
    "timeframe_months": 6,
    "budget": "none",
    "internet": "unreliable",
    "device": "old_laptop",
    "electricity": "stable",
}
BUDGET_CAP_USD = {"none": 0, "low": 20, "medium": 100}

# --- Evidence scoring (blueprint 7.3 / 7.4) ---
EVIDENCE_DIMS = ["R", "Q", "A", "T", "C"]
BASE_ALPHA = {k: 0.2 for k in EVIDENCE_DIMS}
MIN_EVIDENCE_DIMS = 3          # minimum observed dimensions to score at all
MIN_SOURCE_RELIABILITY = 0.4   # hard eligibility threshold
M_MIN, M_MAX = 0.7, 1.5        # bounds on adaptive weight multipliers
# (context dimension, value, evidence dimension, delta)
ADAPT_RULES = [
    ("budget", "none", "A", 0.20),
    ("internet", "unreliable", "A", 0.25),
    ("internet", "offline_mostly", "A", 0.30),
    ("device", "phone_only", "A", 0.20),
]
T_HALF_LIFE_YEARS = 3.0        # temporal relevance halves every 3 years since last check

# --- Relevance screening (blueprint 5.3): R = w1*D + w2*C + w3*P + w4*I ---
REL_WEIGHTS = (0.30, 0.25, 0.15, 0.30)
REL_RETAIN, REL_DEFER = 0.40, 0.30
DEFER_PENALTY = 0.6

# --- Question selection (blueprint 5.4 heuristic) ---
CONF_KNOWN = 0.75              # above this we treat a dimension as known
LAMBDA_EFFORT = 0.05
STOP_THRESHOLD = 0.05
MAX_QUESTIONS = 6

# --- Interactions (blueprint 6) ---
INTERACTION_ACCEPT = 0.03
INTERACTION_DEFER = 0.01

# --- Confidence by evidence type ---
EVIDENCE_CONF = {"self_reported": 0.75, "inferred": 0.5, "demonstrated": 0.95}

# --- Live resource discovery (YouTube Data API v3) ---
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "")
YT_CACHE_TTL_DAYS = 7
YT_MAX_SKILLS_PER_BUILD = 10        # each skill costs ~101 quota units (search 100 + videos.list 1)
YT_MAX_UNITS_PER_SESSION = 2000     # hard stop well below the free daily quota of 10,000
YT_MIN_RELEVANCE = 0.35
YT_KEEP_PER_SKILL = 3

# --- Interest discovery (for learners who do not know what they want) ---
DISC_MIN_QUESTIONS = 4
DISC_MAX_QUESTIONS = 7
DISC_MARGIN = 0.07                  # stop when the best role leads the runner-up by this much (cosine fit)
DISC_PRIOR = 0.25


# --- Free-tier LLM routing: Groq only (free plan is ~100 requests per model per day from mid-December 2026) ---
LLM_USAGE_PATH = ROOT / "runs" / "llm_usage.json"
LLM_CACHE_PATH = ROOT / "runs" / "llm_cache.json"
LLM_DAILY_BUDGET = int(os.getenv("LLM_DAILY_BUDGET", "150"))      # total model calls per day
LLM_PHRASE = os.getenv("LLM_PHRASE", "0") == "1"                  # reword fixed questions with the model (off: saves quota)
# Model ids change often, so the default is to ask Groq which models your key can use. Each model has its own daily allowance.
# Preferred order when several are available (first substring match wins); anything else usable is added after these.
MODELS = {"groq": os.getenv("GROQ_MODELS", "auto")}       # "auto" asks Groq which models your key can use; or list ids to prefer
# Used only if the /models discovery call fails in auto mode. Keep these editable
# because Groq model availability and ids can change over time.
GROQ_FALLBACK_MODELS = os.getenv(
    "GROQ_FALLBACK_MODELS", "llama-3.3-70b-versatile,llama-3.1-8b-instant,openai/gpt-oss-20b"
)
DAILY_LIMIT = {"groq": int(os.getenv("GROQ_DAILY_LIMIT", "90"))}  # per model, kept under the real cap
BASE_URLS = {"groq": "https://api.groq.com/openai/v1"}

# --- Voice ---
STT_MODEL = os.getenv("STT_MODEL", "whisper-large-v3-turbo")
STT_DAILY_LIMIT = int(os.getenv("STT_DAILY_LIMIT", "1800"))       # Groq free: 2,000 requests/day
TTS_VOICE = os.getenv("TTS_VOICE", "en-NG-EzinneNeural")
TTS_FALLBACK_VOICE = "en-US-AriaNeural"
TTS_MAX_CHARS = 700

# --- Storage and schedule ---
DB_PATH = os.getenv("DB_PATH", str(ROOT / "runs" / "domainbridge.db"))
DEFAULT_TZ = os.getenv("DEFAULT_TZ", "Africa/Lagos")
REMINDER_LEAD_MIN = 5
SCHEDULE_DAYS_AHEAD = 14
TIME_SLOTS = {"morning": [(7, 30)], "afternoon": [(13, 0)], "late": [(16, 30)], "evening": [(19, 30)]}
MAX_BITES_PER_DAY = 4
COMMUNITY_PATH = ROOT / "data" / "community.json"

# --- Telegram companion (free): buddy invitations, session reminders, weekly group prompt ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_BOT_USERNAME = os.getenv("TELEGRAM_BOT_USERNAME", "")
MISSED_AFTER_HOURS = 3
LINK_CODE_MINUTES = 15

# Groq sits behind a firewall that rejects the default Python request signature (HTTP 403, "error code: 1010"), so always send our own.
USER_AGENT = "DomainBridge/1.0 (learning-pathway app)"
GROQ_PREFERRED = ["llama-3.1-8b-instant", "gpt-oss-20b", "llama-3.3-70b", "qwen", "gpt-oss-120b", "llama", "gemma", "kimi", "mixtral", "deepseek"]
GROQ_NOT_CHAT = ("whisper", "tts", "guard", "embed", "orpheus", "playai", "moderation", "safeguard")
MAX_MODELS_IN_CHAIN = 6
