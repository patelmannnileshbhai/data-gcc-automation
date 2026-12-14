from urllib.parse import unquote
"""Employee 1 — official-domain crawler. Extracts real people, designations and corporate e-mails and keeps the page text as
evidence for the RAG gate (core/rag_verify.py).

crawl() returns a dict (never raises for site problems):
  recs      candidate contacts  [{full_name,email,designation,company_name,website_url,country,industry,source_url,via}]
  pages     [{url, lines}]      page text kept as retrieval evidence
  reason    '' | unreachable | parked | no_people | no_emails | no_match | country_unknown
  people / emails / fetched / site_ok / country / company / origin / detail
"""
import html as htmllib, json, re, time, threading, unicodedata, urllib.robotparser as rp
from collections import Counter
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup
from . import settings as st
from .config import COUNTRIES

UA = "ForitusPulseBot/1.0 (business-contact research; honours robots.txt)"
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
# fallback paths (tried after the team/about links discovered on the homepage)
PAGES = ["/leadership", "/management", "/team", "/our-team", "/about-us", "/about", "/board-of-directors", "/leadership-team",
         "/management-team", "/our-people", "/people", "/who-we-are", "/about-us/leadership", "/company/leadership",
         "/about-us/management", "/contact-us", "/contact", "/en/about-us", "/en/leadership", "/press-releases", "/news", "/media", "/executives"]
LINK_RE = re.compile(r"team|leader|management|board|people|about|contact|director|executive|investor|press-release|media-centre|news|staff|profile|who-we-are|our-story|company|"
                     r"الإدارة|القيادة|فريق|من-نحن|من نحن|اتصل", re.I)
PRIO = [(re.compile(r"press-release|media|investor|news", re.I), 1), (re.compile(r"leader|management|team|board|director|executive|people|profile|staff|الإدارة|القيادة|فريق", re.I), 0),
        (re.compile(r"about|who-we-are|company|من-نحن|من نحن", re.I), 1), (re.compile(r"contact|اتصل", re.I), 2)]
PARKED = re.compile(r"domain (is )?for sale|buy this domain|this domain (may be|is) (for sale|parked)|parked (free|domain)", re.I)

EMAIL_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._%+\-]{0,63}@[a-zA-Z0-9\-]+(?:\.[a-zA-Z0-9\-]+)+")
AT_RE = re.compile(r"\s*[\[\(\{]\s*at\s*[\]\)\}]\s*|\s+\(at\)\s+", re.I)
DOT_RE = re.compile(r"\s*[\[\(\{]\s*dot\s*[\]\)\}]\s*|\s+\(dot\)\s+", re.I)
CF_RE = re.compile(r"email-protection#([0-9a-fA-F]{6,})")
DESIG_RE = re.compile(
    r"\b(chief\s+[a-z]+(?:\s+[a-z]+)?\s+officer|c[eftomsi]o|founder|co-?founder|managing\s+(?:director|partner)|general\s+manager|"
    r"(?:executive\s+|regional\s+|technical\s+|sales\s+|operations\s+|finance\s+|commercial\s+|marketing\s+|project\s+|associate\s+|deputy\s+|assistant\s+)?director|"
    r"head\s+of\s+[a-z&]+(?:\s+[a-z&]+)?|(?:senior\s+|executive\s+|group\s+)?vice\s+president|vp|president|chairman|chairwoman|"
    r"partner|owner|(?:senior\s+|regional\s+|operations\s+|sales\s+|project\s+|general\s+|country\s+|branch\s+|finance\s+|hr\s+|it\s+)?manager)\b"
    r"|المدير\s+العام|الرئيس\s+التنفيذي|رئيس\s+مجلس\s+الإدارة|المؤسس|مدير", re.I)
_PART = r"(?:(?:bin|bint|ibn|abu|al|el|van|von|de|da|di|le|la)\s+)"
NAME_EN = re.compile(r"^[A-Z][A-Za-z'’\-\.]+(?:\s+" + _PART + r"?[A-Z][A-Za-z'’\-\.]+){1,4}$")
NAME_AR = re.compile(r"^[؀-ۿ]{2,}(?:\s+[؀-ۿ]{2,}){1,3}$")
TITLE_PRE = re.compile(r"^(mr|mrs|ms|miss|dr|eng|prof|sheikh|sheikha|h\.?e\.?|capt|captain)\.?\s+", re.I)
PARTICLES = {"bin", "bint", "ibn", "abu", "al", "el", "van", "von", "de", "da", "di", "le", "la"}
STOP = {"team", "about", "contact", "us", "our", "leadership", "management", "company", "group", "services", "board", "the",
        "and", "of", "meet", "read", "more", "view", "profile", "message", "from", "welcome", "home", "news", "careers",
        "business", "development", "solutions", "engineering", "finance", "human", "resources", "operations", "marketing", "sales",
        "projects", "technology", "information", "customer", "support", "quality", "health", "safety", "environment", "supply",
        "chain", "corporate", "strategy", "investor", "relations", "legal", "compliance", "procurement", "real", "estate", "oil",
        "gas", "privacy", "policy", "terms", "conditions", "phone", "email", "tel", "office", "address", "location", "learn",
        "click", "here", "all", "rights", "reserved", "copyright", "follow", "download", "brochure", "general", "enquiries",
        "inquiries", "head", "regional", "international", "global", "national", "emirates", "arab", "saudi", "qatar", "kuwait",
        "oman", "bahrain", "dubai", "abu", "dhabi", "riyadh", "doha", "muscat", "manama", "executive", "director", "officer",
        "chairman", "president", "senior", "vice", "partner", "manager", "founder", "limited", "llc", "ltd", "trading", "holding"}
SPLIT = re.compile(r"\s+[-–—]\s+|\s*\|\s*|\s*,\s*|\s*:\s*|\s*\n\s*")
SLD2 = {"co", "com", "net", "org", "gov", "edu", "ac", "sch"}
CITIES = {"United Arab Emirates": ["dubai", "abu dhabi", "sharjah", "ajman", "ras al khaimah", "fujairah", "umm al quwain", "uae", "u.a.e", "united arab emirates"],
          "Saudi Arabia": ["riyadh", "jeddah", "dammam", "khobar", "jubail", "makkah", "madinah", "kingdom of saudi arabia", "ksa", "saudi arabia"],
          "Qatar": ["doha", "lusail", "al wakrah", "qatar"], "Kuwait": ["kuwait city", "hawalli", "salmiya", "kuwait"],
          "Oman": ["muscat", "salalah", "sohar", "sultanate of oman", "oman"], "Bahrain": ["manama", "muharraq", "kingdom of bahrain", "bahrain"]}

_robots, _rlock = {}, threading.Lock()


# ---------- fetching ----------
def allowed(url):
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    with _rlock:
        cached = _robots.get(base)
        r = cached[0] if cached and time.time() - cached[1] < 86400 else None
    if r is None:
        r = rp.RobotFileParser()
        try:
            resp = requests.get(base + "/robots.txt", headers={"User-Agent": UA}, timeout=5)
            r.parse(resp.text.splitlines() if resp.status_code == 200 else [])
        except Exception:
            r.parse([])
        with _rlock:
            _robots[base] = (r, time.time())
    return r.can_fetch(UA, url)


def _decode(r):
    """Decode with the declared charset, else sniff it (requests defaults to Latin-1, which garbles Arabic names)."""
    ct = r.headers.get("content-type", "")
    if "charset=" in ct.lower():
        try:
            return r.content.decode(ct.lower().split("charset=")[1].split(";")[0].strip(), "replace")
        except Exception:
            pass
    m = re.search(rb"<meta[^>]+charset=[\"']?([\w\-]+)", r.content[:4000], re.I)
    for enc in ([m.group(1).decode("ascii", "ignore")] if m else []) + ["utf-8", r.apparent_encoding or "latin-1"]:
        try:
            return r.content.decode(enc)
        except Exception:
            continue
    return r.content.decode("utf-8", "replace")


# HTTP_SESSION_V1
import threading as _http_threading

_http_local = _http_threading.local()

def _http_session():
    if not hasattr(_http_local, "session"):
        _http_local.session = requests.Session()
    return _http_local.session


# PDF_SUPPORT_V1
def fetch_pdf(url):
    from .pdf_extractor import extract_pdf_lines
    from html import escape

    if not allowed(url):
        return None

    try:
        with _http_session().get(
            url,
            timeout=(5, 9),
            stream=True,
            allow_redirects=False
        ) as r:
            if r.status_code != 200:
                return None

            data = bytearray()
            for chunk in r.iter_content(65536):
                data.extend(chunk)
                if len(data) > 5 * 1024 * 1024:
                    return None

            if not data.startswith(b"%PDF-"):
                return None

        lines = extract_pdf_lines(bytes(data))

        if not lines:
            return None

        return "<html><body>" + "".join(
            "<p>" + escape(line) + "</p>"
            for line in lines
        ) + "</body></html>"

    except Exception:
        return None


def fetch(url, render=None, render_on_block=False):
    """HTML text or None. JS-heavy pages (and bot-blocked ones when render_on_block) are re-fetched through Playwright."""
    if not allowed(url):
        return None
    html, blocked = None, False
    try:
        r = _http_session().get(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "en,ar;q=0.8"}, timeout=(5, 9), allow_redirects=True)
        if r.status_code == 200 and "html" in r.headers.get("content-type", "html").lower():
            html = _decode(r)
        elif r.status_code in (401, 403, 429, 503):
            blocked = True
    except Exception:
        blocked = True
    if render and (blocked and render_on_block):
        html = render(url) or html
    elif html is not None and render and len(BeautifulSoup(html, "lxml").get_text(" ", strip=True)) < 250:
        html = render(url) or html           # JS-rendered site → Playwright
    return html


# ---------- people ----------
def is_name(s):
    s = TITLE_PRE.sub("", s.strip())
    if not s or len(s) > 50 or DESIG_RE.search(s) or any(w.lower().strip(".,") in STOP for w in s.split()):
        return None
    return s if (NAME_EN.match(s) or NAME_AR.match(s)) else None


def extract_people(lines):
    out = {}

    def add(n, t):
        t = re.sub(r"\s+", " ", t).strip(" -–—|,:")[:60]
        if re.search(
            r"\b(?:analytics setup|website development|"
            r"software development|digital marketing|"
            r"search optimization|contact us)\b",
            n, re.I
        ):
            return
        out.setdefault(n, t)
    for i, l in enumerate(lines):
        if len(l) > 90 or not DESIG_RE.search(l):
            continue
        name = des = None
        for part in SPLIT.split(l):
            if not part:
                continue
            n = is_name(part)
            if n and not name:
                name = n
            elif DESIG_RE.search(part) and not des:
                des = part
        if name and des:
            add(name, des); continue
        for j in (i - 1, i + 1, i - 2):
            if 0 <= j < len(lines) and is_name(lines[j]):
                add(is_name(lines[j]), l); break
    return out


def _ascii(s):
    try:
        from unidecode import unidecode
        s = unidecode(s)
    except ImportError:
        s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", s.lower())


def name_parts(name):
    n = TITLE_PRE.sub("", name.strip())
    parts = [_ascii(p) for p in n.split() if p.lower() not in PARTICLES]
    return [p for p in parts if p]


def forms(f, l):
    return {"first.last": f"{f}.{l}", "firstlast": f + l, "flast": f[0] + l, "f.last": f"{f[0]}.{l}", "first_last": f"{f}_{l}",
            "first-last": f"{f}-{l}", "last.first": f"{l}.{f}", "lastfirst": l + f, "firstl": f + l[0], "first.l": f"{f}.{l[0]}",
            "lfirst": l[0] + f, "last.f": f"{l}.{f[0]}", "first": f, "last": l}


def match_email(name, emails):
    """-> (email, 'full'|'weak') or None. 'weak' = only the first or last name appears in the address."""
    parts = name_parts(name)
    if len(parts) < 2:
        return None
    f, l = parts[0], parts[-1]
    fm = forms(f, l)
    full = {v for k, v in fm.items() if k not in ("first", "last")}
    flat_full = {re.sub(r"[^a-z]", "", v) for v in full}
    weak = None
    for e in sorted(emails):
        loc = e.split("@")[0].lower()
        flat = re.sub(r"[^a-z]", "", loc)
        if loc in full or flat in flat_full:
            return e, "full"
        if len(f) >= 3 and len(l) >= 3 and f in flat and l in flat and len(flat) <= len(f) + len(l) + 2:
            return e, "full"
        if weak is None and ((len(f) >= 4 and loc == f) or (len(l) >= 4 and loc == l)):
            weak = e
    return (weak, "weak") if weak else None


def pattern_of(name, email):
    parts = name_parts(name)
    if len(parts) < 2:
        return None
    for k, v in forms(parts[0], parts[-1]).items():
        if email.split("@")[0].lower() == v:
            return k
    return None


def decode_cf(hexstr):
    try:
        k = int(hexstr[:2], 16)
        return "".join(chr(int(hexstr[i:i + 2], 16) ^ k) for i in range(2, len(hexstr), 2))
    except Exception:
        return ""


def jsonld_people(soup):
    res = []
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "")
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, dict):
                if d.get("@type") == "Person" and d.get("name") and d.get("jobTitle"):
                    res.append((d["name"], d["jobTitle"], (d.get("email") or "").replace("mailto:", "")))
                stack += [v for v in d.values() if isinstance(v, (dict, list))]
            elif isinstance(d, list):
                stack += d
    return res


def card_people(soup):
    """A mailto link inside a card that holds exactly one person (name + job title) is an explicit person→e-mail link."""
    res = []
    for a in soup.select('a[href^="mailto:"]'):
        email = unquote(a["href"][7:].split("?")[0]).strip().lower()
        if "@" not in email:
            continue
        node = a
        for _ in range(5):
            node = node.parent
            if node is None or node.name in ("body", "html"):
                break
            lines = [re.sub(r"\s+", " ", l).strip() for l in node.get_text("\n").split("\n")]
            lines = [l for l in lines if l]
            if len(lines) > 16:
                break
            ppl = extract_people(lines)
            if len(ppl) == 1:
                n, t = next(iter(ppl.items()))
                if match_email(n, {email}) == (email, "full"):
                    res.append((n, t, email))
                break
            if len(ppl) > 1:
                break
    return res


# ---------- company / country ----------
def sld(domain):
    p = domain.lower().split(".")
    return p[-3] if len(p) >= 3 and p[-2] in SLD2 else (p[-2] if len(p) >= 2 else domain)


def same_company_domain(a, b):
    return a == b or a.endswith("." + b) or b.endswith("." + a) or sld(a) == sld(b)


def country_evidence(domain, text):
    c = Counter()
    low = text.lower()
    for name, v in COUNTRIES.items():
        if domain.endswith(v["tld"]):
            c[name] += 3
        c[name] += 2 * len(re.findall(r"\+\s?\(?" + v["phone"] + r"\)?|\b00\s?" + v["phone"] + r"\b", text))
        for kw in CITIES[name]:
            n = len(re.findall(r"\b" + re.escape(kw) + r"\b", low))
            if n:
                c[name] += min(n, 3)
        if v["ar"] in text:
            c[name] += 1
    return c


def detect_country(domain, text, hint, trust_hint=False):
    ev = country_evidence(domain, text)
    # Search query and seed hints are not independent location evidence.
    if hint in COUNTRIES and domain.endswith(COUNTRIES[hint]["tld"]):
        return hint
    best = ev.most_common(2)
    if best and best[0][1] >= 3 and (len(best) == 1 or best[0][1] > best[1][1]):
        return best[0][0]
    return None


GENERIC_TITLE = {"home", "welcome", "homepage", "about us", "contact us", "official website", "official site", "index", "main"}


def company_of(soup, domain):
    og = soup.find("meta", property="og:site_name")
    if og and og.get("content", "").strip():
        return og["content"].strip()[:80]
    t = soup.title.get_text(strip=True) if soup.title else ""
    for seg in re.split(r"\s*[|\-–—:·»]\s*", t):
        if 2 < len(seg) <= 60 and seg.lower().strip() not in GENERIC_TITLE:
            return seg[:80]
    return domain.split(".")[0].title()


# ---------- crawl ----------
def _mk_page(url, lines):
    return {"url": url, "lines": lines[:700]}


def crawl(domain, country_hint=None, industry=None, render=None, max_pages=None, abort=None, infer_patterns=False, trust_hint=False, priority_urls=None):
    abort = abort or (lambda: False)
    max_pages = int(max_pages or st.get("max_pages"))
    out = dict(recs=[], pages=[], reason="", people=0, emails=0, fetched=0, site_ok=False, country=None, company=None,
               origin=None, detail="", candidates=0)
    # 1) homepage (https://domain, then www.)
    home = origin = None
    for u in ("https://" + domain, "https://www." + domain):
        if abort():
            return out
        home = fetch(u, render, render_on_block=True)
        if home is not None:
            origin = u; break
    if home is None:
        out["reason"] = "unreachable"; return out
    out["origin"] = origin
    if PARKED.search(home[:20000]):
        out["reason"] = "parked"; return out
    out["site_ok"] = True

    people, src, explicit, emails, texts = {}, {}, {}, set(), []
    email_src = {}
    out["public_emails"] = email_src
    out["public_phones"] = []
    explicit_src = {}
    state = {"company": None}

    def ingest(url, html, first=False):
        soup = BeautifulSoup(html, "lxml")
        for el in soup.select("[data-cfemail]"):               # Cloudflare e-mail obfuscation
            em = decode_cf(el.get("data-cfemail", ""))
            if em:
                if el.name == "a":
                    el["href"] = "mailto:" + em
                el.string = em
        for a in soup.find_all("a", href=CF_RE):
            em = decode_cf(CF_RE.search(a["href"]).group(1))
            if em:
                a["href"] = "mailto:" + em
        if first:
            state["company"] = company_of(soup, domain)
        extra = []
        for n, t, e in jsonld_people(soup):
            nm = is_name(n)
            if nm:
                people.setdefault(nm, t); src.setdefault(nm, url); extra.append(f"{nm} - {t}")
                if e:
                    explicit.setdefault(nm, set()).add(e.lower())
                    explicit_src.setdefault((nm, e.lower()), url)
                    emails.add(e.lower())
                    email_src.setdefault(e.lower(), set()).add(url)
        page_date = None
        for meta in soup.select('meta[property="article:modified_time"], meta[property="article:published_time"], meta[itemprop="dateModified"], meta[itemprop="datePublished"]'):
            value = meta.get("content", "")
            if re.match(r"^\d{4}-\d{2}-\d{2}", value):
                page_date = value[:10]
                break
        for s in soup(["script", "style", "noscript", "template"]):
            s.decompose()
        links = []
        for a in soup.find_all("a", href=True):
            h = urljoin(url, a["href"]).split("#")[0]
            pu = urlparse(h)
            if pu.scheme in ("http", "https") and pu.netloc and same_company_domain(pu.netloc.lower().split(":")[0].removeprefix("www."), domain) \
                    and (LINK_RE.search(pu.path + " " + a.get_text(" ", strip=True)[:40])
                         or (pu.path.lower().endswith(".pdf")
                             and re.search(r"annual|report|profile|press|management|leadership|contact|brochure", h, re.I))):
                links.append(h)
        for n, t, e in card_people(soup):
            nm = is_name(n)
            if nm:
                people.setdefault(nm, t); src.setdefault(nm, url)
                explicit.setdefault(nm, set()).add(e)
                explicit_src.setdefault((nm, e), url)
        if first or re.search(r"/contact(?:[-_/]|$)", urlparse(url).path, re.I):
            for a in soup.select('a[href^="tel:"]'):
                out["public_phones"].append((a["href"][4:], url))
        mail = [unquote(a["href"][7:].split("?")[0]).strip().lower() for a in soup.select('a[href^="mailto:"]')]
        text = AT_RE.sub("@", DOT_RE.sub(".", htmllib.unescape(soup.get_text("\n"))))
        for e in mail + [x.lower().rstrip(".") for x in EMAIL_RE.findall(text)]:
            if "@" not in e or re.search(r"\.(png|jpe?g|gif|svg|webp|css|js)$", e):
                continue
            ed = e.split("@")[1]
            if same_company_domain(ed, domain):
                emails.add(e)
                email_src.setdefault(e, set()).add(url)
        lines = [re.sub(r"\s+", " ", l).strip() for l in text.split("\n")]
        lines = [l for l in lines if l][:1500]
        for n, t in extract_people(lines).items():
            if n not in people:
                people[n] = t; src[n] = url
        texts.append(" ".join(lines[:400]))
        page = _mk_page(url, lines + extra)
        if page_date:
            page["page_date"] = page_date
        out["pages"].append(page)
        return links

    t0 = time.time()
    seen = {origin}
    disc = ingest(origin, home, first=True)
    out["fetched"] = 1
    rank = lambda u: min([p for rx, p in PRIO if rx.search(urlparse(u).path)] or [3])
    disc = sorted(dict.fromkeys(disc), key=rank)[:8]
    hints = [u for u in (priority_urls or []) if urlparse(u).scheme in ("http", "https") and (urlparse(u).hostname or "").lower().removeprefix("www.") == domain.lower().removeprefix("www.")]
    queue = list(dict.fromkeys(hints + [u for u in disc if u not in seen] + [origin.rstrip("/") + p for p in PAGES]))
    discovered = set(disc)
    attempts = 0
    max_attempts = max_pages * 2
    while queue:
        queue.sort(key=lambda u: (
            0 if u in hints else 1 if u in discovered else 2,
            rank(u)
        ))
        url = queue.pop(0)
        if out["fetched"] >= max_pages or attempts >= max_attempts or abort():
            break
        if url in seen:
            continue
        seen.add(url)
        attempts += 1
        if urlparse(url).path.lower().endswith(".pdf"):
            html = fetch_pdf(url)
        else:
            html = fetch(url, render)
        if html is None:
            continue
        more = ingest(url, html)
        discovered.update(more)
        for link in sorted(set(more), key=rank)[:4]:
            if link not in seen and link not in queue and len(queue) < 40:
                queue.insert(0, link) if rank(link) == 0 else queue.append(link)
        out["fetched"] += 1
        time.sleep(float(st.get("crawl_delay")))      # polite per-domain rate limit

    out["company"] = state["company"] or domain
    out["people"], out["emails"] = len(people), len(emails)
    out["country"] = detect_country(domain, " ".join(texts), country_hint, trust_hint)
    if not people:
        out["reason"] = "no_people"; return out
    if not emails:
        out["reason"] = "no_emails"; out["detail"] = f"{len(people)} names, 0 e-mails"; return out
    country = out["country"]
    out["country"] = country
    if not country:
        out["reason"] = "country_unknown"; return out

    # Only published addresses; never infer unobserved mailboxes.
    matched = {}
    for n in people:
        candidates = {e for e in explicit.get(n, set())
                      if EMAIL_RE.fullmatch(e) and same_company_domain(e.split("@")[1], domain)}
        if len(candidates) > 1:
            continue
        if candidates:
            e = next(iter(candidates))
            matched[n] = (e, "card", explicit_src[(n, e)])
            continue
        # A strong name match must also appear on the person's source page.
        candidates = [e for e in emails if src.get(n) in email_src.get(e, set())
                      and match_email(n, {e}) == (e, "full")]
        if len(candidates) > 1:
            continue
        if len(candidates) == 1:
            matched[n] = (candidates[0], "name", src[n])
            continue

        # First-name email with dedicated profile evidence
        weak_matches = set()

        for page in out["pages"]:
            url = page["url"]
            slug = urlparse(url).path.lower().strip("/").split("/")[-1]
            name_slug = "-".join(name_parts(n))
            text = " ".join(page["lines"]).lower()

            if not name_slug or slug != name_slug:
                continue

            if n.lower() not in text or people[n].lower() not in text:
                continue

            for e in emails:
                if (
                    match_email(n, {e}) == (e, "weak")
                    and url in email_src.get(e, set())
                    and e.lower() in text
                ):
                    weak_matches.add((e, url))

        if len({e for e, url in weak_matches}) == 1:
            e, url = sorted(weak_matches)[0]
            matched[n] = (e, "name", url)
            
    owners = Counter(e for e, _, _ in matched.values())
    for n, (e, via, source) in matched.items():
        if owners[e] != 1:
            continue
        out["recs"].append({
            "full_name": n,
            "email": e,
            "designation": people[n],
            "company_name": out["company"],
            "website_url": origin,
            "country": country,
            "industry": industry,
            "source_url": source,
            "via": via
        })

    out["candidates"] = len(out["recs"])

    if not out["recs"]:
        out["reason"] = "no_match"
        from .verifier import ROLE
        general = sum(bool(ROLE.match(e.split("@")[0])) for e in emails)
        personal = len(emails) - general
        out["detail"] = (
            f"{len(people)} names | "
            f"{personal} potential personal emails | "
            f"{general} general emails | 0 matched"
        )

    return out
