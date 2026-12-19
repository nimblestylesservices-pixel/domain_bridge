"""Free-tier LLM router for Groq. Built for tiny daily quotas.

 - Rotates across Groq models (limits are per model, so four models are four budgets).
 - Counts usage per model per day (persisted), enforces a global daily budget, skips exhausted models.
 - Fails over to the next model on 429/413/5xx/network errors; disables a model id that does not exist.
 - Caches every answer on disk so repeated prompts cost nothing.
 - Speaks the OpenAI-compatible chat API only, using the standard library (no SDK needed)."""
import hashlib
import json
import time
import urllib.error
import urllib.request
from datetime import date
from . import config


def _post_json(url, headers, payload, timeout):
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST",
                                 headers={"User-Agent": config.USER_AGENT, "Accept": "application/json", **headers, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _get_json(url, headers, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, "Accept": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def http_error_message(e):
    """The provider's own explanation, e.g. 'Invalid API Key', instead of a bare status code."""
    body = ""
    try:
        body = e.read().decode("utf-8", "replace").strip()
        data = json.loads(body)
        err = data.get("error", data)
        return (err.get("message") if isinstance(err, dict) else str(err)) or body[:200]
    except Exception:
        text = " ".join(body.split())[:200]                      # a non-JSON body (for example 'error code: 1010') is the real clue
        return text or str(getattr(e, "reason", "") or e)[:200]


class LLMRouter:
    def __init__(self, keys=None, models=None, transport=None, usage_path=None, cache_path=None, daily_budget=None,
                 limits=None, base_urls=None, timeout=30, getter=None, discover=None):
        self.keys = keys if keys is not None else {"groq": config.GROQ_API_KEY}
        models = models if models is not None else config.MODELS
        self.chain = [(p, m.strip()) for p in ("groq",) if self.keys.get(p)
                      for m in (models.get(p) or "").split(",") if m.strip() and m.strip().lower() != "auto"]
        self.wants_auto = "auto" in (models.get("groq") or "auto").lower() or not (models.get("groq") or "").strip()
        self.discover = (transport is None) if discover is None else discover       # tests that inject a transport never touch the network
        self.getter = getter or _get_json
        self.available_models = None      # ids Groq says this key can use (None until discovered)
        self._discovered = False
        self.transport = transport or _post_json
        self.usage_path = usage_path or config.LLM_USAGE_PATH
        self.cache_path = cache_path or config.LLM_CACHE_PATH
        self.budget = daily_budget if daily_budget is not None else config.LLM_DAILY_BUDGET
        self.limits = limits or config.DAILY_LIMIT
        self.base_urls = base_urls or config.BASE_URLS
        self.timeout = timeout
        self.dead = set()                 # model ids that do not exist (this process)
        self.cooldown = {}                # (provider, model) -> epoch seconds
        self.last_endpoint = None
        self.last_error = ""
        self.errors = {}                  # model -> its most recent error, so a failing setup shows every model
        self._usage = self._load(self.usage_path)
        self._cache = self._load(self.cache_path)

    # -- persistence -----------------------------------------------------------
    @staticmethod
    def _load(path):
        try:
            return json.loads(open(path, encoding="utf-8").read())
        except Exception:
            return {}

    @staticmethod
    def _save(path, data):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            open(path, "w", encoding="utf-8").write(json.dumps(data))
        except OSError:
            pass

    def available(self):
        return bool(self.keys.get("groq")) and (bool(self.chain) or self.discover)

    def ensure_chain(self):
        """Ask Groq which models this key can use, drop configured ids that don't exist, and add usable ones. Runs once."""
        if self._discovered or not self.discover or not self.keys.get("groq"):
            return
        self._discovered = True
        try:
            data = self.getter(self.base_urls["groq"] + "/models", {"Authorization": f"Bearer {self.keys['groq']}"}, self.timeout)
            ids = [m["id"] for m in data.get("data", []) if m.get("active", True) and m.get("id")]
        except Exception as e:
            self.last_error = f"groq model list: {type(e).__name__}: {http_error_message(e) if hasattr(e, 'read') else e}"
            # Model discovery is a convenience, not a prerequisite for chat. In `auto`
            # mode a blocked /models request previously left the router with an empty
            # chain, so every Groq feature silently behaved as though the key were dead.
            # Fall back to known chat ids, then let normal chat errors fail over between
            # them. Explicitly configured ids are already in self.chain and are preserved.
            if self.wants_auto and not self.chain:
                fallback = config.GROQ_FALLBACK_MODELS
                self.chain = [("groq", model.strip()) for model in fallback.split(",") if model.strip()]
            return
        self.available_models = ids
        usable = [m for m in ids if not any(x in m.lower() for x in config.GROQ_NOT_CHAT)]
        configured = [m for p, m in self.chain if p == "groq" and m in usable]
        rank = lambda m: next((i for i, k in enumerate(config.GROQ_PREFERRED) if k in m.lower()), len(config.GROQ_PREFERRED))
        extra = sorted((m for m in usable if m not in configured), key=lambda m: (rank(m), m))
        self.chain = [("groq", m) for m in (configured + extra)[:config.MAX_MODELS_IN_CHAIN]]
        if self.wants_auto and not self.chain:
            self.chain = [("groq", model.strip()) for model in config.GROQ_FALLBACK_MODELS.split(",") if model.strip()]
            self.last_error = "Groq returned no active chat models; using GROQ_FALLBACK_MODELS."

    # -- usage -----------------------------------------------------------------
    def _today(self):
        d = str(date.today())
        if self._usage.get("day") != d:
            self._usage = {"day": d, "total": 0, "by": {}}
        return self._usage

    def used_today(self):
        return self._today()["total"]

    def _count(self, key):
        u = self._today()
        u["total"] += 1
        u["by"][key] = u["by"].get(key, 0) + 1
        self._save(self.usage_path, u)

    # -- main call -------------------------------------------------------------
    def chat(self, system, user, json_mode=False, temperature=0.2, max_tokens=700, use_cache=True):
        ck = hashlib.sha256(json.dumps([system, user, json_mode, round(temperature, 1)]).encode()).hexdigest()
        if use_cache and ck in self._cache:
            return self._cache[ck]
        self.ensure_chain()
        if not self.chain or self._today()["total"] >= self.budget:
            return None
        for provider, model in self.chain:
            key = f"{provider}:{model}"
            if key in self.dead or self.cooldown.get((provider, model), 0) > time.time():
                continue
            if self._today()["by"].get(key, 0) >= self.limits.get(provider, 50):
                continue
            payload = {"model": model, "temperature": temperature, "max_tokens": max_tokens,
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            for attempt in (1, 2):
                try:
                    data = self.transport(self.base_urls[provider] + "/chat/completions", {"Authorization": f"Bearer {self.keys[provider]}"}, payload, self.timeout)
                    text = data["choices"][0]["message"]["content"]
                    if not isinstance(text, str) or not text.strip():
                        raise ValueError("Groq returned an empty chat response")
                    self._count(key)
                    self.last_endpoint = key
                    if use_cache and text:
                        self._cache[ck] = text
                        self._save(self.cache_path, self._cache)
                    return text
                except urllib.error.HTTPError as e:
                    code = e.code
                    self.last_error = f"{provider}:{model} HTTP {code}: {http_error_message(e)}"
                    self.errors[key] = self.last_error
                    if code == 400 and json_mode and attempt == 1:
                        payload.pop("response_format", None)           # model without JSON mode: retry plain
                        continue
                    if code in (404, 400):
                        self.dead.add(key)
                    elif code == 429:
                        self.cooldown[(provider, model)] = time.time() + 60
                    break
                except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError, OSError) as e:
                    self.last_error = f"{provider}:{model} {type(e).__name__}: {e}"
                    self.errors[key] = self.last_error
                    self.cooldown[(provider, model)] = time.time() + 30
                    break
        return None
