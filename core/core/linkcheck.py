"""Link health with a cache. A link is only dropped on a definitive 'gone' answer (404/410, private or removed video);
network trouble returns None (unknown) so an offline demo never throws away good resources."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from . import config

TTL = 7 * 86400
OEMBED = "https://www.youtube.com/oembed?format=json&url="


def _status(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "DomainBridge/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status


class LinkChecker:
    def __init__(self, status_fn=None, cache_path=None):
        self.status_fn = status_fn or _status
        self.cache_path = cache_path or (config.ROOT / "runs" / "link_cache.json")
        try:
            self.cache = json.loads(open(self.cache_path, encoding="utf-8").read())
        except Exception:
            self.cache = {}

    def check(self, url):
        """True = alive, False = gone, None = unknown."""
        if not url:
            return None
        hit = self.cache.get(url)
        if hit and time.time() - hit["t"] < TTL:
            return hit["ok"]
        target = OEMBED + urllib.parse.quote(url, safe="") if "youtube.com/watch" in url else url
        try:
            ok = self.status_fn(target) < 400
        except urllib.error.HTTPError as e:
            ok = False if e.code in (401, 403, 404, 410) and "youtube.com/watch" in url or e.code in (404, 410) else None
        except Exception:
            ok = None
        if ok is not None:
            self.cache[url] = {"t": time.time(), "ok": ok}
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                open(self.cache_path, "w", encoding="utf-8").write(json.dumps(self.cache))
            except OSError:
                pass
        return ok
