# DomainBridge (web app MVP, free tier)

Helps people find a path into tech and builds a plan that fits their real life: time, budget, internet, device, electricity,
and how they actually learn. A standard browser frontend (with the original Streamlit UI still available), Groq as the only language model, and free-tier-first services.

## What it does

- **Goal discovery** for people who don't know what they want: a warm conversation first, then optional guided cards that build on what they already shared, followed by 2-3 possible directions with reasons. Everyday cues include writing/copywriting, content creation, design, event planning, helping people, tracking results and practical problem-solving.
- **10 domains**: data analytics, data science, AI engineering, web frontend, web backend (Python or JavaScript), UI/UX design, graphic design, cybersecurity (defence and offence), DevOps/cloud, digital marketing.
- **A feasible plan**: skills in order, a rhythm that fits the person (5-25 minute bites for short-burst learners, long blocks for others), real resources with links, and clear reasons for every choice. Concept-first or practice-first learners get steps that start the way they prefer.
- **More sources**: live YouTube videos (links checked), curated courses, social "quick explainer" search links (TikTok, Instagram, X, Facebook, DEV), and curated creators.
- **Calendar**: download a standard `.ics` file; every session has an alarm. Works in Google, Apple and Outlook calendars.
- **Voice**: speak your answers (Groq Whisper) and hear replies (free text-to-speech, English). Starting a recording or sending a reply stops current speech; a stop control is also available.
- **Community**: free communities matched to the domain and country, plus a DomainBridge community (nickname + PIN sign-in, a home group per domain, study-buddy matching).
- **Progress tracking**: log study time, mark steps complete, and see percent done, weekly minutes, streak and whether you're ahead, on track or behind. Plans and progress are saved to a free nickname + PIN account (the profile can stay private) and restored on any device.
- **Telegram companion (free, optional)**: members who link Telegram get study-buddy invitations with Accept/Decline buttons, session reminders with Done/Snooze/Skip, and the weekly prompt is posted in the home groups. It is a notifier for the community, not a second chat app.
- **Agents**: Guide (interviews and discovery), Planner, Scout and Verifier (a LangGraph state graph), and a Coach (weekly check-in that adapts the plan to what the learner actually did).

## Run it locally

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                     # add GROQ_API_KEY for Groq-powered features
uvicorn frontend.server:app --reload --host 0.0.0.0 --port 8000
```

Open **http://localhost:8000** in your browser (or VS Code's Simple Browser). The standard HTML/CSS/JavaScript frontend is served by a small FastAPI adapter and uses the same conversation engine and planning logic as before. It has no Node/npm build step. Your `.env` stays on the backend; the Groq key is never sent to the browser. The interface includes voice recording (Groq Whisper; allow microphone access), spoken replies, a persistent plan-action menu and `.ics` calendar downloads. Share personal experience in your own words; story-like messages get an open follow-up before guided discovery. Telegram membership remains user-controlled: after joining the web community, click the invite link to join the Telegram group; the bot welcomes members there. The app cannot add Telegram users to a group without their explicit action. The existing Streamlit interface is still available with `streamlit run app_streamlit.py`.

Optional commands:

```bash
python run_telegram.py        # second terminal: the Telegram companion (needs TELEGRAM_BOT_TOKEN)
python -m pytest -q tests
python check_setup.py         # tests your configured keys and services
```

The app runs with **no keys** (rule-based guide, curated resources, YouTube search links). Add `GROQ_API_KEY` for model-assisted free-text understanding and voice input. `GROQ_MODELS=auto` asks Groq which models are enabled for your key; if model discovery is blocked, the router tries the comma-separated `GROQ_FALLBACK_MODELS` list instead. If Groq still fails, run `python check_setup.py` for the provider error and next steps. Add `YOUTUBE_API_KEY` for live video recommendations (free key from Google Cloud: enable "YouTube Data API v3").

### Built for the free tier

Groq's free plan allows about **100 requests per model per day**. So: planning, scoring, verifying and choosing questions use **no** model calls;
the model reads free text only when the rules could not, and **one batched call rates videos for a whole plan**. Answers are cached on disk,
usage is counted per model per day (`runs/llm_usage.json`), calls rotate across four Groq models, and `LLM_DAILY_BUDGET` stops everything before a wall.
A normal conversation costs roughly 0 to 3 calls. Model ids change, so edit `GROQ_MODELS` if one stops working; a model that returns "not found" is skipped.
The YouTube free quota is about 100 searches a day; results are cached for 7 days and a session cap stops runaway use.

## Community

`data/community.json` holds a directory of real, free communities and one **home group** per domain.
To open the DomainBridge community, create a group per domain (Telegram, Discord or WhatsApp, your choice) and paste its invite link under `homes.<domain>`.
Joining is opt-in with a nickname and a 4-8 digit PIN (stored as a salted hash; no email or phone number is collected).
Only the nickname, goal, weekly hours and study time are visible to others, and an optional note is shown only after both buddies accept.
Add your own trusted local groups to the directory (entries without a URL are never shown). Have rules and a moderator for each group before inviting beginners.

## Check your setup (proves each key works)

```bash
python check_setup.py
```
or open the web app sidebar and choose **🔧 Setup check**. Each line is ✅ passed, ❌ failed (with the provider's own error message and the fix), ⚠️ a warning, or ➖ skipped because the optional key isn't set.
It tests: Groq (a real model call), Groq Whisper (voice input, using a one-second silent recording), edge-tts (voice replies), YouTube (a real search),
the Telegram bot token, your community group (found, bot is admin, invite link valid), LangGraph, the domain packs and the database.
If voice input fails the message says why (wrong key, no access to the speech model, rate limit) and which setting to change (`STT_MODEL`).

## Telegram companion

1. In Telegram, open **@BotFather**, send `/newbot`, and put the token and username in `.env`.
2. Create the real community group: follow **`docs/TELEGRAM_COMMUNITY_SETUP.md`** (about 10 minutes; includes the fix for "I can't create a group").
3. Run `python run_telegram.py` on the **same computer** as the web app: both share `runs/domainbridge.db`. Reminders are checked every minute while it runs.
4. A member signs in to the community in the web app, chooses **Get Telegram notifications**, and sends `/link CODE` to the bot (the code lasts 15 minutes). `/stop` turns it off.
5. Home groups: `python tools/setup_group.py` saves the invite link and group id for you; to give one domain its own group run it with the domain id.
Nothing is sent to anyone who has not linked. WhatsApp is deliberately not included because Meta charges per message.
Hosting note: free hosts that sleep or wipe disks would break reminders, so for the demo run both programs on one machine; a hosted version needs a shared free Postgres.

## Future roadmap: hybrid RAG (not implemented in this MVP)

RAG is a future phase only: this version does not build a retrieval index or use RAG to filter skills or domain information. For now, the structured domain packs stay the source of truth for decisions (what to learn, in what order, what fits the learner's constraints), because structured data is auditable and doesn't hallucinate.
RAG will be added **alongside** them, not instead of them:
1. **Grounded answers**: learners can ask "what does this course cover?" or "is this enough for a junior role?"; answers are retrieved from verified course pages, syllabi and the pack facts, with citations, and say "I don't know" when the sources don't cover it.
2. **Noise filtering for domain information**: new sources (course pages, documentation, real job postings) are chunked, scored for source reliability, recency, duplication (provenance grouping) and relevance to a skill, and only the best evidence is turned into *candidate* pack facts for a human reviewer to approve.
3. Retrieval uses keyword search (BM25) first, because Groq's free plan has no embeddings and the corpus is small; embeddings can follow.

## Extending

- **New domain**: add a JSON file to `data/packs/`, or draft one with `python tools/draft_pack.py "Mobile app development (Flutter)" mobile_flutter`
  (the pack-builder agent; drafts go to `data/packs_drafts/` and are never loaded until you review them).
- **Creators to follow**: add `"creators": {"skill_id": [{"name","platform","handle","url"}]}` to a pack.
- **Later**: the engine (`core/engine.py`) is channel-neutral, so more channels can be added without touching the logic.

## Your review jobs

Every pack is **provisional** (`reviewed: false`). Data analytics is your field; the other nine need someone who works in each field to skim them.
1. Fix facts, hours and levels, then set `reviewed: true`.
2. Collect real job postings per role and set `src_jobs_sample` to `valid`; until then it is shown but never counted as support.
3. Replace "(pick a free playlist)" placeholders with real links, or let live search fill them. Confirm cloud and TryHackMe free-tier terms.
4. Create the community groups and add the links.
5. **Not tested against the real services** (my sandbox has no network): Groq, YouTube, Telegram, edge-tts. They are covered by mocked tests; run each once with your keys.

## Layout

```
frontend/            standard HTML/CSS/JS frontend + FastAPI API   app_streamlit.py   alternate UI
build.py             wires everything from .env         core/engine.py   conversation engine (Guide agent)
core/agents.py       Planner, Scout, Verifier on LangGraph
core/llm_router.py   Groq free-tier router: model rotation, per-model quotas, cache, budget
core/discovery.py    goal discovery     core/community.py   directory, sign-in, study buddies
core/progress.py     progress monitoring   core/diagnostics.py   the setup check
core/schedule.py     slots and .ics     core/voice.py       speech-to-text and text-to-speech
core/notifications.py  scheduled reminders and prompts   channels/telegram.py   Telegram companion   run_telegram.py
core/decision.py, pathway.py, questions.py, context*.py, live_resources.py, linkcheck.py, storage.py, audit.py, packcheck.py
data/packs/*.json    10 domain packs    data/community.json   directory and home groups
tools/draft_pack.py  pack-builder agent   tools/setup_group.py  real Telegram community group   docs/   setup guides   tests/   the test suite
```
