"""All user-changeable settings (edited on the Settings page, stored in SQLite, applied live)."""
import os, threading
from . import database as db
from .config import BROWSER_LABELS, ENGINE_LABELS

E = os.environ.get
FIELDS = [
 dict(key="verify_mode", group="Email verification", label="Verification mode", type="select", options=["auto", "strict", "mx_only"], default="auto",
      help="auto = strict (SMTP mailbox check) when outbound port 25 is open, otherwise MX-only. Use “Check port 25” below."),
 dict(key="smtp_helo", group="Email verification", label="SMTP HELO hostname", type="text", default="localhost"),
 dict(key="smtp_from", group="Email verification", label="SMTP MAIL FROM address", type="text", default=E("SMTP_FROM", "verify@foritus.com"),
      help="Strict mode only. Prefer an address on a domain you own."),
 dict(key="rag_enabled", group="RAG auto-verify", label="Auto verify / reject with RAG", type="bool", default=True,
      help="Every candidate is checked against the company's own crawled pages (retrieval + evidence scoring) before the e-mail checks."),
      dict(
    key="allow_catch_all",
    group="Email verification",
    label="Allow unconfirmed catch-all emails",
    type="bool",
    default=False,
    help="Allow catch-all contacts only with explicit permission."
),
 dict(key="rag_min_score", group="RAG auto-verify", label="RAG minimum score (0–100)", type="int", min=20, max=95, default=60,
      help="Higher = stricter. 60 needs the name and job title on the site plus an e-mail tied to that person."),
 dict(key="infer_emails", group="RAG auto-verify", label="Infer e-mails from the company's own pattern", type="select", options=["off", "strict_only", "always"], default="strict_only",
      help="Many sites list names without e-mails. If one real address shows the pattern (first.last@…), other listed people get that pattern — "
           "strict_only keeps them only when the SMTP mailbox check passes (needs open port 25); always = MX-only guess (less reliable)."),
 dict(key="workers", group="Speed & browsers", label="Parallel company crawls", type="int", min=1, max=64, default=int(E("WORKERS", "16"))),
 dict(key="search_parallel", group="Speed & browsers", label="Parallel searches", type="int", min=1, max=10, default=4),
 dict(key="browsers_enabled", group="Speed & browsers", label="Use Playwright browsers", type="bool", default=E("BROWSERS_ENABLED", "1") == "1"),
 dict(key="browser_instances", group="Speed & browsers", label="Browser instances running in parallel", type="int", min=1, max=11, default=3),
 dict(key="browser_profiles", group="Speed & browsers", label="Browsers to use", type="multi", options=list(BROWSER_LABELS),
      default="chrome,edge,firefox,safari,opera,brave,vivaldi,samsung,uc,iphone,pixel", labels=BROWSER_LABELS,
      help="Chrome/Edge/Opera/Brave/Vivaldi are real if installed. Safari/iPhone = WebKit engine. Samsung, UC and Pixel are emulated (their identity + phone screen)."),
 dict(key="search_every_browser", group="Speed & browsers", label="Run every search in every selected browser", type="bool", default=False,
      help="Most coverage, but slower. Off = each search uses the next browser in turn, so all of them are still used."),
 dict(key="opera_path", group="Speed & browsers", label="Opera install path (optional)", type="text", default="", help="Auto-detected on Windows; set only if Opera isn't found."),
 dict(key="search_mode", group="Speed & browsers", label="Search page loading", type="select", options=["browsers_first", "http_first"], default="browsers_first",
      help="http_first is faster; browsers_first is more reliable against blocks."),
 dict(key="search_engines", group="Search engines", label="Search engines to use", type="multi", options=list(ENGINE_LABELS),
      default="ddg,bing,brave,yahoo,startpage,mojeek,ddg_lite,ask", labels=ENGINE_LABELS,
      help="Engines that block automated traffic are skipped for a few minutes automatically, then retried."),
 dict(key="engines_per_query", group="Search engines", label="Engines asked per query (results merged)", type="int", min=1, max=10, default=3,
      help="Each query goes to this many different engines, so one blocked engine never starves the run."),
 dict(key="search_pages", group="Search engines", label="Result pages per engine", type="int", min=1, max=3, default=1),
 dict(key="time_budget", group="Speed & browsers", label="Time budget per run (seconds, 0 = none)", type="int", min=0, max=3600, default=0,
      help="Stop collecting after this long and deliver whatever is verified (never padded)."),
 dict(key="quick_seconds", group="Speed & browsers", label="⚡ Quick run length (seconds)", type="int", min=5, max=600, default=60,
      help="10 s is too short to open a browser, search, crawl and verify — 45–90 s is realistic."),
 dict(key="page_timeout", group="Crawling", label="Page timeout (seconds)", type="int", min=4, max=60, default=12),
 dict(key="crawl_delay", group="Crawling", label="Delay between pages of one site (seconds)", type="float", min=0, max=5, default=0.1),
 dict(key="max_pages", group="Crawling", label="Max pages per company", type="int", min=2, max=18, default=8),
 dict(key="default_size", group="Defaults", label="Default batch size", type="select", options=["200", "400", "600", "800", "1000"], default="200"),
 dict(key="auto_export", group="Defaults", label="Save CSV + Excel files automatically after every batch", type="bool", default=True,
      help="Files go to the exports/ folder next to app.py (and stay downloadable on the Batches page)."),
 dict(key="brave_api_key", group="Search providers", label="Brave API key", type="secret", default=E("BRAVE_API_KEY", "")),
 dict(key="tavily_api_key", group="Search providers", label="Tavily API key", type="secret", default=E("TAVILY_API_KEY", "")),
 dict(key="exa_api_key", group="Search providers", label="Exa API key", type="secret", default=E("EXA_API_KEY", "")),
 dict(key="searxng_url", group="Search providers", label="SearXNG URL (self-hosted)", type="text", default=E("SEARXNG_URL", "")),
]
_BY = {f["key"]: f for f in FIELDS}
_cache, _lock = None, threading.Lock()


def _coerce(f, raw):
    t = f["type"]
    if t == "bool":
        return raw in (True, 1, "1", "true", "True", "on")
    if t in ("int", "float"):
        v = (int if t == "int" else float)(raw)
        if v < f["min"] or v > f["max"]:
            raise ValueError(f"{f['label']}: must be {f['min']}–{f['max']}")
        return v
    if t == "select":
        if str(raw) not in f["options"]:
            raise ValueError(f"{f['label']}: invalid option")
        return str(raw)
    if t == "multi":
        v = [x for x in (raw.split(",") if isinstance(raw, str) else raw) if x in f["options"]]
        if not v:
            raise ValueError(f"{f['label']}: pick at least one")
        return ",".join(v)
    return str(raw).strip()


def _load():
    global _cache
    with _lock:
        if _cache is None:
            stored, out = db.kv_all(), {}
            for f in FIELDS:
                try:
                    out[f["key"]] = _coerce(f, stored[f["key"]]) if f["key"] in stored else f["default"]
                except Exception:
                    out[f["key"]] = f["default"]
            _cache = out
        return _cache


def get(key):
    return _load()[key]


def public():
    cur = _load()
    out = []
    for f in FIELDS:
        d = {k: v for k, v in f.items() if k != "default"}
        d["value"] = "" if f["type"] == "secret" else cur[f["key"]]
        if f["type"] == "secret":
            d["set"] = bool(cur[f["key"]])
        out.append(d)
    return out


def update(data):
    global _cache
    errors = []
    for k, raw in data.items():
        f = _BY.get(k)
        if not f or (f["type"] == "secret" and raw in ("", None)):
            continue
        try:
            db.kv_set(k, _coerce(f, raw) if f["type"] != "bool" else int(_coerce(f, raw)))
        except Exception as e:
            errors.append(str(e))
    with _lock:
        _cache = None
    return errors


def reset():
    global _cache
    db.kv_clear()
    with _lock:
        _cache = None
