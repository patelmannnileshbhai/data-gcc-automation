"""Employee 1 — discovery: parallel multi-browser (Playwright) + multi-engine search, pipelined crawl → RAG gate → verify.

Search engines (Settings → Search engines): DuckDuckGo, DDG Lite, Bing, Yahoo, Brave Search, Startpage, Mojeek, Ecosia, Yandex, Ask.
Each query is sent to N engines in parallel and the results are merged; engines that block us are benched for a few minutes.
Browsers (Settings → Browsers): Chrome, Edge, Firefox, Safari/WebKit, Opera, Brave, Vivaldi, Samsung, UC, iPhone, Pixel.
"""
import base64, html as htmllib, os, random, re, threading, time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from urllib.parse import quote, unquote, urljoin, urlparse
from bs4 import BeautifulSoup
import requests
from . import database as db, verifier, website_extractor as wx, rag_verify as rag, settings as st
from .config import COUNTRIES, INDUSTRIES

CH = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
MOB = dict(viewport={"width": 412, "height": 915}, is_mobile=True, has_touch=True, device_scale_factor=2)
PROFILES = {   # name -> how it is driven. channel/exec = real installed browser; otherwise bundled engine + that browser's identity
    "chrome":  dict(engine="chromium", channel="chrome", ua=CH),
    "edge":    dict(engine="chromium", channel="msedge", ua=CH + " Edg/131.0.0.0"),
    "firefox": dict(engine="firefox"),
    "safari":  dict(engine="webkit"),
    "opera":   dict(engine="chromium", exec="opera", ua=CH + " OPR/115.0.0.0"),
    "brave":   dict(engine="chromium", exec="brave", ua=CH),
    "vivaldi": dict(engine="chromium", exec="vivaldi", ua=CH + " Vivaldi/7.0"),
    "samsung": dict(engine="chromium", mobile=True, ua="Mozilla/5.0 (Linux; Android 14; SAMSUNG SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/25.0 Chrome/121.0.0.0 Mobile Safari/537.36"),
    "uc":      dict(engine="chromium", mobile=True, ua="Mozilla/5.0 (Linux; U; Android 13; en-US; SM-A546E Build/TP1A.220624.014) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/100.0.4896.58 UCBrowser/15.5.0.1306 Mobile Safari/537.36"),
    "iphone":  dict(engine="webkit", device="iPhone 14"),
    "pixel":   dict(engine="chromium", device="Pixel 7"),
}
_EXEC = {   # real-install locations: (Windows env var, relative path) / unix paths
    "opera":   [("LOCALAPPDATA", "Programs/Opera/opera.exe"), ("ProgramFiles", "Opera/opera.exe"), ("ProgramFiles(x86)", "Opera/opera.exe"),
                "/usr/bin/opera", "/Applications/Opera.app/Contents/MacOS/Opera"],
    "brave":   [("ProgramFiles", "BraveSoftware/Brave-Browser/Application/brave.exe"), ("ProgramFiles(x86)", "BraveSoftware/Brave-Browser/Application/brave.exe"),
                ("LOCALAPPDATA", "BraveSoftware/Brave-Browser/Application/brave.exe"), "/usr/bin/brave-browser", "/usr/bin/brave",
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"],
    "vivaldi": [("LOCALAPPDATA", "Vivaldi/Application/vivaldi.exe"), ("ProgramFiles", "Vivaldi/Application/vivaldi.exe"), "/usr/bin/vivaldi",
                "/Applications/Vivaldi.app/Contents/MacOS/Vivaldi"],
}


def _exec_path(kind):
    if kind == "opera":
        p = st.get("opera_path")
        if p and os.path.exists(p):
            return p
    for c in _EXEC.get(kind, []):
        f = os.path.join(os.environ.get(c[0], ""), c[1]) if isinstance(c, tuple) and os.environ.get(c[0]) else (c if isinstance(c, str) else None)
        if f and os.path.exists(f):
            return f
    return None


BLOCK = {"linkedin.com", "facebook.com", "instagram.com", "twitter.com", "x.com", "youtube.com", "wikipedia.org", "duckduckgo.com",
         "mojeek.com", "bing.com", "google.com", "yelp.com", "glassdoor.com", "indeed.com", "pinterest.com", "tiktok.com",
         "crunchbase.com", "zoominfo.com", "yellowpages.ae", "wikimedia.org", "amazon.com", "apple.com", "microsoft.com",
         "yahoo.com", "brave.com", "startpage.com", "ecosia.org", "yandex.com", "yandex.ru", "ask.com", "qwant.com", "reddit.com",
         "quora.com", "medium.com", "t.me", "whatsapp.com", "tripadvisor.com", "zawya.com", "dnb.com", "kompass.com", "opencorporates.com",
         "trustpilot.com", "mapquest.com", "clutch.co", "goodfirms.co", "bayt.com", "naukrigulf.com", "gulftalent.com", "bloomberg.com",
         "reuters.com", "forbes.com", "wikidata.org", "github.com", "scribd.com", "slideshare.net", "issuu.com", "archive.org", "bit.ly",
         "w3.org", "schema.org", "googleapis.com", "gstatic.com", "cloudflare.com", "msn.com", "aol.com", "oath.com", "yimg.com", "bingj.com"}
HREF_RE = re.compile(r"""href=["']([^"']+)["']""", re.I)

# ---------- search engines ----------
ENGINES = {   # name -> url(q_quoted, page_index)
    "ddg":       lambda q, p: f"https://html.duckduckgo.com/html/?q={q}" + (f"&s={p * 30}&dc={p * 30 + 1}" if p else ""),
    "ddg_lite":  lambda q, p: f"https://lite.duckduckgo.com/lite/?q={q}" + (f"&s={p * 30}" if p else ""),
    "bing":      lambda q, p: f"https://www.bing.com/search?q={q}&count=30&first={p * 30 + 1}",
    "yahoo":     lambda q, p: f"https://search.yahoo.com/search?p={q}&b={p * 10 + 1}",
    "brave":     lambda q, p: f"https://search.brave.com/search?q={q}&offset={p}&source=web",
    "startpage": lambda q, p: f"https://www.startpage.com/sp/search?query={q}&page={p + 1}",
    "mojeek":    lambda q, p: f"https://www.mojeek.com/search?q={q}&s={p * 10 + 1}",
    "ecosia":    lambda q, p: f"https://www.ecosia.org/search?q={q}&p={p}",
    "yandex":    lambda q, p: f"https://yandex.com/search/?text={q}&p={p}",
    "ask":       lambda q, p: f"https://www.ask.com/web?q={q}&page={p + 1}",
}


class Health:
    """Benches an engine for a few minutes after 3 empty answers in a row (blocked / captcha)."""
    def __init__(self):
        self.s, self.l = {}, threading.Lock()

    def usable(self, n):
        with self.l:
            return time.time() >= self.s.get(n, {}).get("until", 0)

    def record(self, n, count):
        with self.l:
            d = self.s.setdefault(n, {"ok": 0, "empty": 0, "streak": 0, "until": 0, "urls": 0})
            if count:
                d["ok"] += 1; d["streak"] = 0; d["urls"] += count
            else:
                d["empty"] += 1; d["streak"] += 1
                if d["streak"] >= 3:
                    d["until"] = time.time() + 180; d["streak"] = 0

    def snapshot(self):
        with self.l:
            return {n: {"ok": d["ok"], "empty": d["empty"], "urls": d["urls"], "benched": d["until"] > time.time()} for n, d in self.s.items()}


health = Health()


def engine_stats():
    return health.snapshot()


# ---------- browsers ----------
class BrowserPool:
    """One Playwright instance on its own thread (the sync API is thread-bound). Owns a subset of the browser profiles."""
    def __init__(self):
        self._ex = ThreadPoolExecutor(1, thread_name_prefix="pw")
        self.profiles = []; self._i = 0
        self._pw = None; self._b = {}; self._fail = set(); self._bad = set()
        self.disabled = False
        self.counts = Counter(); self.mode = {}

    def _init(self):
        if self._pw is None:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()

    def _browser(self, name):
        prof = PROFILES[name]; bt = getattr(self._pw, prof["engine"]); tries = []
        if prof.get("channel"): tries.append({"channel": prof["channel"]})
        if prof.get("exec"):
            path = _exec_path(prof["exec"])
            if path: tries.append({"executable_path": path})
        tries.append({})                                  # bundled engine, presenting that browser's identity
        for extra in tries:
            k = (prof["engine"], tuple(sorted(extra.items())))
            if k in self._fail:
                continue
            if k in self._b:
                self.mode[name] = "real" if extra else "emulated"; return self._b[k]
            try:
                self._b[k] = bt.launch(headless=True, **extra)
                self.mode[name] = "real" if extra else "emulated"; return self._b[k]
            except Exception:
                self._fail.add(k)
        self._bad.add(name); return None

    def _render(self, url, timeout, want):
        try:
            self._init()
        except Exception:
            self.disabled = True; return None
        names = [want] if want else self.profiles
        name = b = None
        for _ in range(len(names)):
            n = names[self._i % len(names)]; self._i += 1
            if n in self._bad:
                continue
            b = self._browser(n)
            if b:
                name = n; break
        if not b:
            if not want and all(n in self._bad for n in names):
                self.disabled = True
            return None
        prof = PROFILES[name]
        kw = {"ignore_https_errors": True}
        if prof.get("device"):
            d = dict(self._pw.devices.get(prof["device"], {})); d.pop("default_browser_type", None); kw.update(d)
        if prof.get("ua"): kw["user_agent"] = prof["ua"]
        if prof.get("mobile"): kw.update(MOB)
        try:
            ctx = b.new_context(**kw)
        except Exception:
            return None
        try:
            ctx.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())  # faster loads
            pg = ctx.new_page()
            pg.goto(url, timeout=timeout * 1000, wait_until="domcontentloaded")
            try:
                pg.wait_for_load_state("networkidle", timeout=1000)
            except Exception:
                pg.wait_for_timeout(400)
            html = pg.content(); self.counts[name] += 1
            return html
        except Exception:
            return None
        finally:
            try: ctx.close()
            except Exception: pass

    def render(self, url, timeout, profile=None):
        try:
            return self._ex.submit(self._render, url, timeout, profile).result(timeout + 30)
        except Exception:
            return None


class MultiPool:
    """All selected browsers split across parallel instances."""
    def __init__(self):
        self.pools, self._i, self._l = [], 0, threading.Lock()

    def _active(self):
        if not st.get("browsers_enabled"):
            return []
        names = [p for p in st.get("browser_profiles").split(",") if p in PROFILES] or list(PROFILES)
        n = max(1, min(st.get("browser_instances"), len(names)))
        with self._l:
            while len(self.pools) < n:
                self.pools.append(BrowserPool())
            act = self.pools[:n]
            for k, p in enumerate(act):
                p.profiles = names[k::n]
        return [p for p in act if not p.disabled and p.profiles]

    @property
    def disabled(self):
        return not st.get("browsers_enabled") or (bool(self.pools) and all(p.disabled for p in self.pools))

    @property
    def counts(self):
        c = Counter()
        for p in self.pools:
            c.update(p.counts)
        return c

    @property
    def mode(self):
        m = {}
        for p in self.pools:
            m.update(p.mode)
        return m

    def render(self, url, timeout=None):
        act = self._active()
        if not act:
            return None
        with self._l:
            p = act[self._i % len(act)]; self._i += 1
        return p.render(url, timeout or st.get("page_timeout"))

    def render_all(self, url, timeout=None):
        """Load the same URL in EVERY selected browser in parallel."""
        act = self._active()
        jobs = [(p, n) for p in act for n in p.profiles]
        if not jobs:
            return []
        t = timeout or st.get("page_timeout")
        with ThreadPoolExecutor(len(jobs)) as ex:
            return [r for r in ex.map(lambda j: j[0].render(url, t, j[1]), jobs) if r]


pool = MultiPool()


# ---------- queries ----------
EN_TEMPLATES = ("{kw} companies in {c} official website", "{kw} services provider {c} official company website", "{kw} companies {c} leadership team site:{tld}", "{kw} {c} management team about us", "{kw} {c} directors contact us",
                '{kw} company {c} "managing director" email', '{kw} {c} "our team" "general manager"', "{kw} {c} board of directors CEO",
                'site:{tld} {kw} "meet the team"', '{kw} {c} "chief executive officer" "@"')


def build_queries(countries, industry):
    inds = [industry] if industry in INDUSTRIES else list(INDUSTRIES)
    qs = []
    for tmpl in EN_TEMPLATES:
        for ind in inds:
            for kw in INDUSTRIES[ind]["en"]:
                for c in countries:
                    qs.append((tmpl.format(kw=kw, c=c, tld=COUNTRIES[c]["tld"]), c, ind))
    for tmpl in ("شركة {kw} {c} فريق الإدارة", "{kw} {c} المدير العام الرئيس التنفيذي"):
        for ind in inds:
            for kw in INDUSTRIES[ind]["ar"]:
                for c in countries:
                    qs.append((tmpl.format(kw=kw, c=COUNTRIES[c]["ar"]), c, ind))
    random.shuffle(qs)
    # CONTACT_FIRST_V2
    contact_queries = []
    for c in countries:
        for ind in inds:
            for kw in INDUSTRIES[ind]["en"][:2]:
                for phrase in ('"email" "managing director"', '"email" "founder"', '"email" "chief executive officer"'):
                    contact_queries.append((f'{kw} {c} {phrase} official company profile', c, ind))
    document_queries = []
    for c in countries:
        for ind in inds:
            for kw in INDUSTRIES[ind]["en"][:2]:
                for phrase in (
                    '"press release" "media contact" "email"',
                    '"annual report" "management" "email"',
                    '"executive profile" "email"'
                ):
                    document_queries.append(
                        (f'{kw} {c} {phrase}', c, ind)
                    )
    contact_queries = document_queries + contact_queries
    qs = list(dict.fromkeys(contact_queries + qs))
    if industry == "technology":
        focused = [(f'Independent {service} provider in {c}, official company website, leadership team and published business email', c, industry)
                   for c in countries for service in ("managed IT services", "software development", "IT consulting", "cybersecurity", "cloud solutions")]
        return contact_queries + [(f'Official {service} company website in {c} with a named founder or managing director profile and their publicly published direct business email address', c, industry) for c in countries for service in ("software development", "IT consulting", "managed IT services")] + focused + [q for q in qs if q not in contact_queries]
    return qs


_rate_lock = threading.Lock()
_next_request = {}

def _pace_engine(name):
    """Space query starts per provider, including concurrent search workers."""
    with _rate_lock:
        now = time.monotonic()
        slot = max(now, _next_request.get(name, now))
        _next_request[name] = slot + 2.0
    if slot > now:
        time.sleep(slot - now)


def _api_urls(q):
    """Try configured providers in order, falling back on errors or empty results."""
    g = st.get
    for provider in ("exa_api", "brave_api", "tavily_api", "searxng"):
        key = g("searxng_url" if provider == "searxng" else provider + "_key")
        if not key or not health.usable(provider):
            continue
        try:
            _pace_engine(provider)
            if provider == "brave_api":
                r = requests.get("https://api.search.brave.com/res/v1/web/search",
                                 params={"q": q, "count": 20},
                                 headers={"X-Subscription-Token": key, "Accept": "application/json"}, timeout=12)
            elif provider == "tavily_api":
                r = requests.post("https://api.tavily.com/search",
                                  json={"query": q, "max_results": 20},
                                  headers={"Authorization": "Bearer " + key}, timeout=15)
            elif provider == "exa_api":
                r = requests.post("https://api.exa.ai/search",
                                  json={"query": q, "numResults": 20},
                                  headers={"x-api-key": key}, timeout=15)
            else:
                r = requests.get(key.rstrip("/") + "/search",
                                 params={"q": q, "format": "json"}, timeout=15)
            r.raise_for_status()
            data = r.json()
            results = (data.get("web", {}).get("results", []) if provider == "brave_api"
                       else data.get("results", []))
            urls = [x["url"] for x in results if isinstance(x, dict) and isinstance(x.get("url"), str)]
            domains = _clean(urls)
            health.record(provider, len(domains))
            if domains or any(db.normalize_domain(u) in DIRECTORIES for u in urls):
                print(f"[SEARCH] {provider}: {len(domains)} domains")
                return urls
        except Exception as e:
            health.record(provider, 0)
            print(f"[SEARCH] {provider} failed: {type(e).__name__}")
    return []


DIRECTORIES = {"goodfirms.co", "yello.ae", "dcciinfo.com", "clutch.co", "arabianlocal.com", "companiesinuae.com", "aeroleads.com", "revenuebase.ai", "getleadwave.io", "getlatka.com"}

def domain_allowed(domain, country=None):
    d = domain.lower().rstrip(".")
    # NON_COMPANY_SOURCES_V1
    non_company = {
        "thefreedictionary.com",
        "computerhope.com",
        "dictionary.cambridge.org",
        "mastodon.social",
        "dictionary.com",
        "vocabulary.com",
        "merriam-webster.com",
        "pressbooks.pub",
        "forbesmiddleeast.com",
        "newswire.com",
        "issuewire.com",
        "rocketreach.co",
        "prospeo.io",
        "konaequity.com",
        "arabian.ceo",
        "manhom.com",
        "telecomreviewarabia.com",
        "worldgovernmentssummit.org",
        "albayan.ae",
        "borsatalkhaleej.com",
    }
    if any(d == h or d.endswith("." + h) for h in non_company):
        return False

    # INFRASTRUCTURE_FILTER_V1
    excluded = ("equilar.com", "blob.core.windows.net", "amazonaws.com",
                "googleusercontent.com", "storage.googleapis.com", "cloudfront.net")
    if any(d == host or d.endswith("." + host) for host in excluded):
        return False
    if any(d == b or d.endswith("." + b) for b in BLOCK | DIRECTORIES | {"addons.mozilla.org", "chromewebstore.google.com", "microsoftedge.microsoft.com", "u.ae"}):
        return False
    suffix = d.rsplit(".", 1)[-1]
    gcc = {v["tld"].lstrip(".") for v in COUNTRIES.values()}
    # Keep globally used country-code domains; require page evidence later.
    if re.search(r"(?:^|\.)(?:gov|govt|edu|ac)\.[a-z]{2}$", d):
        return False
    if len(suffix) == 2 and suffix not in gcc | {"io", "ai", "co", "me", "tv", "cc", "ly"}:
        return False
    return not (country and suffix in gcc and suffix != COUNTRIES[country]["tld"].lstrip("."))


def _clean(urls):
    doms = []
    for h in urls:
        d = db.normalize_domain(h)
        if d and "." in d and domain_allowed(d) and d not in doms:
            doms.append(d)
    return doms


def _http(url):
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:126.0) Gecko/20100101 Firefox/126.0",
                                       "Accept-Language": "en-US,en;q=0.9"}, timeout=10)
        return r.text if r.status_code == 200 else None
    except Exception:
        return None


def _unwrap(h):
    """Search engines wrap result links in redirects (DuckDuckGo uddg=, Bing /ck/a?u=a1…, Yahoo /RU=…/) — recover the real URL."""
    h = htmllib.unescape(h)
    if "uddg=" in h:
        h = unquote(h.split("uddg=")[1].split("&")[0])
    elif "bing.com/ck/a" in h:
        m = re.search(r"[?&]u=([^&]+)", h)
        if not m:
            return None
        v = unquote(m.group(1))
        try:
            h = base64.urlsafe_b64decode(v[2:] + "=" * (-len(v[2:]) % 4)).decode("utf-8", "ignore") if v.startswith("a1") else v
        except Exception:
            return None
    elif "/RU=" in h:
        m = re.search(r"/RU=([^/]+)/", h)
        h = unquote(m.group(1)) if m else h
    if h.startswith("//"):
        h = "https:" + h
    return h if h.startswith("http") else None


def _urls_from(html):
    return [u for u in (_unwrap(h) for h in HREF_RE.findall(html)) if u]


def _engine_domains(name, q, page):
    _pace_engine(name)
    url = ENGINES[name](quote(q), page)
    if st.get("browsers_enabled") and st.get("search_every_browser"):
        out = []
        for h in (pool.render_all(url) or [_http(url)]):       # same query in every selected browser, results merged
            out += _clean(_urls_from(h)) if h else []
        return list(dict.fromkeys(out))
    order = (pool.render, _http) if st.get("search_mode") == "browsers_first" else (_http, pool.render)
    for fn in order:
        h = fn(url)
        d = _clean(_urls_from(h)) if h else []
        if d:
            return d
    return []


_rot, _rotl = [0], threading.Lock()


def _ask_engine(name, q):
    out = []
    for p in range(st.get("search_pages")):
        d = _engine_domains(name, q, p)
        if not d:
            break
        out += d
    health.record(name, len(out))
    return out


def directory_domains(url, country=None):
    """Only explicitly labelled external website links on public directory pages."""
    if db.normalize_domain(url) not in DIRECTORIES or urlparse(url).scheme != "https":
        return []
    html = wx.fetch(url)
    if not html:
        return []
    found = []
    for a in BeautifulSoup(html, "lxml").find_all("a", href=True):
        label = " ".join((a.get_text(" ", strip=True), a.get("title", ""), a.get("aria-label", ""))).lower()
        if not re.search(r"\b(website|visit site|official site)\b", label):
            continue
        link = urljoin(url, a["href"])
        d = db.normalize_domain(link)
        if urlparse(link).scheme == "https" and d and domain_allowed(d, country) and d not in found:
            found.append(d)
        if len(found) >= 12:
            break
    return found


_page_hints = {}
_hint_lock = threading.Lock()

def search(q):
    """Company domains for one query: API provider if configured, otherwise N rotating web engines in parallel (merged)."""
    urls = _api_urls(q)
    doms = _clean(urls)
    with _hint_lock:
        for url in urls:
            d = db.normalize_domain(url)
            if d in doms and urlparse(url).scheme in ("http", "https") and urlparse(url).path.strip("/"):
                hints = _page_hints.setdefault(d, [])
                if url not in hints and len(hints) < 5:
                    hints.append(url)
    for url in [u for u in urls if db.normalize_domain(u) in DIRECTORIES][:1]:
        doms.extend(directory_domains(url))
    doms = list(dict.fromkeys(doms))
    if doms:
        def contact_priority(domain):
            hints = _page_hints.get(domain, [])
            words = ("leadership", "management", "executive",
                     "team", "contact", "press", "annual", ".pdf")
            return sum(
                any(word in urlparse(u).path.lower() for word in words)
                for u in hints
            )
        doms.sort(key=contact_priority, reverse=True)
        return doms
    names = [n for n in st.get("search_engines").split(",") if n in ENGINES]
    if not names:
        return []
    with _rotl:
        s = _rot[0] % len(names); _rot[0] += 1
    order = names[s:] + names[:s]
    order = [n for n in order if health.usable(n)] or order          # everything benched → try anyway
    want = max(1, st.get("engines_per_query"))
    for i in range(0, len(order), want):
        batch = order[i:i + want]
        with ThreadPoolExecutor(len(batch)) as ex:
            res = list(ex.map(lambda n: _ask_engine(n, q), batch))
        merged = list(dict.fromkeys(d for r in res for d in r))
        if merged:
            return merged
    return []


def _seeds():
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "seeds", "domains.txt")
    out = []
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            parts = [x.strip() for x in line.split(",")]
            if line.strip() and not line.startswith("#") and len(parts) >= 3 and parts[1] in COUNTRIES:
                out.append((db.normalize_domain(parts[0]), parts[1], parts[2] if parts[2] in INDUSTRIES else None))
    return out


def run_discovery_job(countries, industry, target_count, stop_event, on_contact=None, state_fn=None, time_budget=None, contact_mode="personal", designation="all"):
    """Collect `target_count` NEW verified contacts. Search, crawl, RAG-gate and verify run as a pipeline; every stage honours
    pause / stop / time budget within about half a second."""
    on_contact = on_contact or db.save_verified_contact
    state_fn = state_fn or (lambda: db.get_state()["state"])
    countries = [c for c in countries if c in COUNTRIES] or list(COUNTRIES)
    tb = st.get("time_budget") if time_budget is None else time_budget
    deadline = time.time() + tb if tb else None
    run_id = db.get_state()["run_id"]
    db.set_state(target=target_count)
    halt = threading.Event()
    saved = 0
    rag_on, min_score = st.get("rag_enabled"), st.get("rag_min_score")
    mode = verifier.effective_mode()
    infer = st.get("infer_emails")
    infer_ok = False  # Only publicly listed email addresses.
    want_ind = industry if industry in INDUSTRIES else None

    def abort():
        return halt.is_set() or stop_event.is_set() or bool(deadline and time.time() > deadline)

    def ctl():
        nonlocal deadline
        while True:
            if stop_event.is_set() or state_fn() == "STOPPED":
                return False
            if state_fn() != "PAUSED":
                break
            time.sleep(0.3)
            if deadline:
                deadline += 0.3                     # paused time doesn't use up the budget
        return not (deadline and time.time() > deadline)

    scope = repr((sorted(countries), want_ind, contact_mode, designation, rag_on, min_score, mode))
    claimed_this_run = set()

    def claim_for_run(d):
        if d in claimed_this_run or db.recently_completed(d, scope):
            return False
        # Legacy claims are not scoped; release them before checking retry cooldown.
        db.release_domain(d)
        if not db.claim_domain(d):
            return False
        claimed_this_run.add(d)
        return True

    def process(domain, hint, ind, trust):
        t0 = time.time()
        if abort():
            db.release_domain(domain); return 0
        res = wx.crawl(domain, hint, ind, render=pool.render, abort=abort, infer_patterns=infer_ok, trust_hint=trust, priority_urls=list(_page_hints.get(domain, ())))
        if abort() and not res["recs"] and contact_mode == "personal":
            db.release_domain(domain); return 0          # cut short by stop/budget → leave it for the next run
        attempts = 1
        while res["reason"] == "unreachable" and attempts < 3:
            if deadline and deadline - time.time() < 20:
                break
            if stop_event.wait(1) or abort():
                break
            attempts += 1
            res = wx.crawl(domain, hint, ind, render=pool.render, abort=abort, infer_patterns=infer_ok, trust_hint=trust, priority_urls=list(_page_hints.get(domain, ())))
        if res["reason"] == "unreachable":
            db.queue_website_retry(domain, hint, ind, trust, attempts)
            res["detail"] = f"{attempts} attempt(s); retry eligible after 24 hours"
        elif abort() and not res["recs"] and contact_mode == "personal":
            db.release_domain(domain); return 0
        else:
            db.clear_website_retry(domain)
        db.bump("scanned")
        recs, n, new, rej, dup, first_rej = res["recs"], 0, 0, 0, 0, ""
        index = rag.build(res) if (recs and rag_on) else None
        scope_text = " ".join(line for page in res["pages"] for line in page["lines"])
        detected_ind, industry_ok = rag.industry_evidence(scope_text, want_ind)
        country_ok = res["country"] in countries
        if res["site_ok"] and res["pages"] and (not country_ok or (want_ind and not industry_ok)):
            res["reason"] = "scope_unconfirmed"
            res["detail"] = (f"Country: {res['country'] or 'unknown'} ({'confirmed' if country_ok else 'unconfirmed'}); "
                             f"industry: {detected_ind or 'unknown'}; requested: {want_ind or 'any'}")
            recs = []
        company_new = 0
        if contact_mode != "personal" and res["site_ok"] and country_ok and (not want_ind or industry_ok):
            from . import company_contacts
            company_new = company_contacts.collect(res, want_ind or detected_ind)
        if contact_mode == "company":
            recs = []
            n = company_new
        from .designations import matches
        before_filter = len(recs)
        recs = [r for r in recs if matches(r.get("designation"), designation)]
        if before_filter and not recs:
            res["detail"] = f"{before_filter} candidate(s); no selected designation"
        for r in recs:
            from .country_guard import country_conflict
            conflict = country_conflict(r)
            if conflict:
                db.add_rejected(run_id, r, "country", conflict, None, r.get("source_url", ""))
                db.bump("rejected"); rej += 1
                first_rej = first_rej or conflict
                continue
            if index:
                a = rag.assess(r, res, index, min_score, want_ind)
                if a["industry"] and not want_ind:
                    r["industry"] = a["industry"]                # file the contact under what the site really does
                r["rag_score"], r["evidence"] = a["score"], a["evidence"]
                if not a["ok"]:
                    db.add_rejected(run_id, r, "rag", a["reason"], a["score"], a["evidence"]); db.bump("rejected"); rej += 1
                    first_rej = first_rej or "RAG: " + a["reason"]; continue
            ok, why = verifier.verify(r, site_checked=res["site_ok"])
            if not ok:
                db.add_rejected(run_id, r, "email", why, r.get("rag_score"), r.get("evidence")); db.bump("rejected"); rej += 1
                first_rej = first_rej or "e-mail check: " + why; continue
            r["verification_status"] = why
            r["verified_at"] = time.time()
            s = on_contact(r)
            if s == "saved":
                new += 1
                if r["country"] in countries and (not want_ind or r.get("industry") == want_ind):
                    n += 1
            elif s == "duplicate":
                dup += 1
        if recs:
            outcome = "contacts" if new else ("duplicate" if dup and not rej else "rejected")
            detail = f"{new} saved · {rej} rejected · {dup} duplicate" + (f" — {first_rej}" if first_rej else "")
        else:
            outcome = res["reason"] or "no_match"
            detail = res["detail"] or f"{res['fetched']} page(s) read"
        if contact_mode == "company" and company_new:
            db.bump("verified", company_new)
        if company_new:
            detail += f" · {company_new} company contact(s) saved"
            if contact_mode == "company": outcome = "contacts"
        db.log_scan(run_id, domain, res["country"] or hint, outcome, detail, res["people"], res["emails"], len(recs), new, rej,
                    res["fetched"], int((time.time() - t0) * 1000))
        completed_outcomes = (
            "contacts", "duplicate", "no_match",
            "no_emails", "no_people", "scope_unconfirmed"
        )
        if (
            not abort()
            and res["site_ok"]
            and outcome in completed_outcomes
            and not rej
        ):
            db.record_completed(domain, scope)
        return n

    cx, sx = ThreadPoolExecutor(st.get("workers")), ThreadPoolExecutor(st.get("search_parallel"))
    crawl_f, search_f = {}, {}

    def submit_crawl(d, c, i, trust=False):
        crawl_f[cx.submit(process, d, c, i, trust)] = d

    try:
        for r in db.due_website_retries(countries, want_ind):
            if domain_allowed(r["domain"], r["country"]) and claim_for_run(r["domain"]):
                submit_crawl(r["domain"], r["country"], r["industry"], bool(r["trust"]))
        for d, c, i in _seeds():                       # seeds first: no search needed
            if c in countries and (not want_ind or i == want_ind) and domain_allowed(d, c) and claim_for_run(d):
                submit_crawl(d, c, i, True)
        all_queries = list(build_queries(countries, industry))
        todo = deque(x for x in all_queries if not db.query_done(x[0]))
        if not todo:
            # Try alternative wording before repeating previously completed searches.
            variants = [(q + suffix, c, i) for q, c, i in all_queries
                        for suffix in (" official company website", " management contact")]
            todo = deque(x for x in variants if not db.query_done(x[0]))
            if not todo:
                todo = deque(all_queries)
        db.set_state(message=f"Discovery started: {len(todo)} search queries queued")
        searching = 0
        refilled = False
        attempted = set()
        while ctl() and saved < target_count:
            while todo and len(search_f) < st.get("search_parallel") and len(crawl_f) < st.get("workers") * 2:
                q, c, i = todo.popleft()
                attempted.add(q)
                search_f[sx.submit(search, q)] = (q, c, i)
            if not search_f and not crawl_f and not todo:
                if not refilled:
                    refilled = True
                    todo.extend(
                        (q + suffix, c, i)
                        for q, c, i in all_queries
                        for suffix in (
                            " official company website",
                            " management contact"
                        )
                        if q + suffix not in attempted
                        and not db.query_done(q + suffix)
                    )
                    if todo:
                        print("[SEARCH] Additional queries queued:", len(todo), flush=True)
                        continue
                print("[SEARCH] Available queries exhausted", flush=True)
                break
            done, _ = wait(list(search_f) + list(crawl_f), timeout=0.5, return_when=FIRST_COMPLETED)
            for f in done:
                if f in search_f:
                    q, c, i = search_f.pop(f)
                    try:
                        doms = f.result()
                    except Exception as exc:
                        print(f"[SEARCH ERROR] {q}: {exc}", flush=True)
                        doms = []
                    searching += 1
                    if doms:
                        db.mark_query(q)
                    for d in doms:
                        if domain_allowed(d, c) and claim_for_run(d):
                            submit_crawl(d, c, i)
                else:
                    domain = crawl_f.pop(f)
                    try:
                        saved += f.result()
                    except Exception as exc:
                        db.release_domain(domain)
                        db.log_scan(run_id, domain, "", "crawl_error", str(exc))
                        print(f"[CRAWL ERROR] {domain}: {exc}", flush=True)
                    db.set_state(found=min(saved, target_count), message=f"Collected {min(saved, target_count)}/{target_count} verified contacts")
            if not done:
                s = db.get_state()
                db.set_state(message=f"Collected {min(saved, target_count)}/{target_count} · {len(search_f)} searches + {len(crawl_f)} sites in progress · {s['scanned']} scanned")
    finally:
        if saved < target_count or stop_event.is_set() or (deadline and time.time() > deadline):
            halt.set()
        for f, d in list(crawl_f.items()):
            if f.cancel():
                db.release_domain(d)
        cx.shutdown(wait=True, cancel_futures=True)
        for f, d in crawl_f.items():
            if not f.cancelled():
                try:
                    saved += f.result()
                except Exception as exc:
                    db.release_domain(d)
                    db.log_scan(run_id, d, "", "crawl_error", str(exc))
        sx.shutdown(wait=False, cancel_futures=True)
    if searching and not db.get_state()["scanned"]:
        db.set_state(message=f"{searching} searches completed; no new eligible domains scanned (previously seen, filtered, or time limit)")
    return saved
