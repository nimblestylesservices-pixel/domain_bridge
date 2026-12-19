"""Live resource discovery from YouTube (Data API v3).

Safety design: the model never invents links. Candidates come from the API (real video ids);
an LLM may only RATE those candidates. Each becomes a Resource flagged origin='live', goes through
the same eligibility and scoring gates as curated resources, and is labelled 'not reviewed'.
Without an API key the app falls back to always-valid YouTube search links (see pathway.search_links).

Cost: search = 100 quota units, videos.list = 1. Results are cached on disk and a per-session
unit budget stops runaway usage."""
import json
import math
import re
import time
import urllib.parse
import urllib.request
from datetime import date
from . import config
from .schemas import Resource

SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"


class QuotaGuard(Exception):
    pass


def parse_duration_minutes(iso):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return None
    d, h, mi, sec = (int(x or 0) for x in m.groups())
    return d * 1440 + h * 60 + mi + sec / 60


def _http_get(url, timeout=10):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT}), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class YouTubeClient:
    def __init__(self, api_key, fetch=None, cache_path=None, ttl_days=None, max_units=None):
        self.key = api_key
        self.fetch = fetch or _http_get
        self.cache_path = cache_path or config.YT_CACHE_PATH
        self.ttl = (ttl_days or config.YT_CACHE_TTL_DAYS) * 86400
        self.max_units = max_units or config.YT_MAX_UNITS_PER_SESSION
        self.units = 0
        self._cache = self._load()

    def _load(self):
        try:
            return json.loads(open(self.cache_path, encoding="utf-8").read())
        except Exception:
            return {}

    def _save(self):
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            open(self.cache_path, "w", encoding="utf-8").write(json.dumps(self._cache))
        except OSError:
            pass

    def _spend(self, n):
        if self.units + n > self.max_units:
            raise QuotaGuard("session quota budget reached")
        self.units += n

    def search_videos(self, query, duration="medium", max_results=8):
        # Version cache entries so earlier, broader 4–20 minute results cannot
        # bypass the current 5–15 minute selection rule.
        ck = f"{query}|{duration}|{max_results}|minutes-5-15-v1"
        hit = self._cache.get(ck)
        if hit and time.time() - hit["t"] < self.ttl:
            return hit["items"]
        self._spend(101)
        params = dict(part="snippet", type="video", q=query, maxResults=max_results, videoDuration=duration,
                      safeSearch="strict", relevanceLanguage="en", key=self.key)
        data = self.fetch(SEARCH_URL + "?" + urllib.parse.urlencode(params))
        ids = [it["id"]["videoId"] for it in data.get("items", []) if it.get("id", {}).get("videoId")]
        items = []
        if ids:
            det = self.fetch(VIDEOS_URL + "?" + urllib.parse.urlencode(dict(part="contentDetails,statistics,snippet", id=",".join(ids), key=self.key)))
            for v in det.get("items", []):
                mins = parse_duration_minutes(v.get("contentDetails", {}).get("duration"))
                if mins is None or not 5 <= mins <= 15:
                    continue
                sn = v.get("snippet", {})
                items.append(dict(id=v["id"], title=sn.get("title", ""), channel=sn.get("channelTitle", ""),
                                  published=(sn.get("publishedAt") or "")[:10] or None, minutes=round(mins, 1),
                                  views=int(v.get("statistics", {}).get("viewCount", 0) or 0)))
        self._cache[ck] = {"t": time.time(), "items": items}
        self._save()
        return items


def duration_bucket(pref):
    """YouTube buckets: short < 4 min, medium 4-20 min, long > 20 min."""
    return "long" if pref == "long" else "medium"


def popularity(views):
    return max(0.0, min(1.0, 0.35 + 0.15 * (math.log10(max(views, 1)) - 2)))


def to_resource(skill, c, relevance, reason):
    pop = popularity(c["views"])
    quality = min(0.75, 0.5 * pop + 0.5 * relevance)
    unit = max(1, int(round(c["minutes"])))
    return Resource(
        resource_id=f"yt_{c['id']}", skill_id=skill.skill_id, title=c["title"], provider=c["channel"] or "YouTube",
        format="short_video" if unit <= 20 else "long_video_course", unit_minutes=unit, total_minutes=unit, chunkable=True,
        cost_usd=0.0, connectivity="download_ok", device_needs="phone_ok" if skill.concept else "low_laptop",
        source_id="src_youtube_live", quality=round(quality, 3), confidence=0.4, verified=False,
        url=f"https://www.youtube.com/watch?v={c['id']}", origin="live", published=c["published"],
        note=("Found live on YouTube, not reviewed. " + (reason or "")).strip())


def learner_summary(ctx):
    keys = ("budget", "internet", "device", "session_length_pref", "format_pref", "completion_history")
    return {k: ctx[k] for k in keys if k in ctx}


def discover(client, provider, pack, skill_ids, ctx, verify=None):
    """Return ({skill_id: [Resource]}, [notes]). Never raises: failures become notes.
    One batched model call rates all skills together (free-tier friendly). `verify(url)` may drop dead links."""
    extras, notes, found_by = {}, [], {}
    bucket = duration_bucket(ctx.get("session_length_pref"))
    for sid in skill_ids[:config.YT_MAX_SKILLS_PER_BUILD]:
        skill = pack.skills[sid]
        query = f"{skill.search_query or skill.name} tutorial for beginners"
        try:
            found = client.search_videos(query, bucket)
        except QuotaGuard:
            notes.append("Live search stopped to protect your YouTube quota; showing curated resources and search links for the rest.")
            break
        except Exception as e:
            notes.append(f"Live search unavailable ({type(e).__name__}); using curated resources and search links.")
            break
        if found:
            found_by[sid] = found
        else:
            notes.append(f"No matching 5–15-minute videos were available for {skill.name}; using curated resources and search links.")
    groups = {sid: (pack.skills[sid].search_query or pack.skills[sid].name,
                    [dict(id=c["id"], title=c["title"], channel=c["channel"], minutes=c["minutes"], published=c["published"]) for c in found])
              for sid, found in found_by.items()}
    ratings = provider.judge_batch(learner_summary(ctx), groups) if groups else {}
    for sid, found in found_by.items():
        byid = {c["id"]: c for c in found}
        keep = sorted(((rel, cid, why) for cid, (rel, why) in ratings.get(sid, {}).items() if cid in byid and rel >= config.YT_MIN_RELEVANCE), reverse=True)
        res = [to_resource(pack.skills[sid], byid[cid], rel, why) for rel, cid, why in keep[:config.YT_KEEP_PER_SKILL]]
        if verify:
            res = [r for r in res if verify(r.url) is not False]
        extras[sid] = res
    return extras, notes
