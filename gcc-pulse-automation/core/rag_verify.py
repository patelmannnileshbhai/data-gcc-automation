"""RAG gate — automatic accept / reject of every candidate contact, grounded in the company's own pages.

How it works (fully local, no LLM, nothing is invented):
  1. INDEX     the text of every page that was crawled for the company is cut into overlapping 3-line chunks (BM25 index)
  2. RETRIEVE  for each candidate the query  "<name> <designation>"  fetches the best-matching chunks
  3. JUDGE     evidence is scored from what was retrieved:
                 name found in a chunk                      up to 35
                 job title in the SAME chunk as the name    25
                 e-mail tied to the person                  card link 25 · name in address 20 · first/last only 8 · pattern guess 4
                 e-mail literally printed on the site       5
                 e-mail domain belongs to the company       5   (mismatch = -40)
                 country confirmed by site evidence         5
                 industry confirmed by site text            5
               score >= threshold (Settings, default 60) → auto-VERIFIED, otherwise auto-REJECTED with the reason.
  4. TAG       the industry is re-detected from the company's own text, so contacts are filed under what the site really does.
The evidence snippet is stored with each verified contact (Contacts search / database), never exported.
"""
import math, re
from collections import Counter, defaultdict
from . import database as db, website_extractor as wx
from .config import INDUSTRIES

_TOK = re.compile(r"[\w؀-ۿ]+", re.U)
_SKIP = {"of", "and", "the", "for", "to", "in", "at", "bin", "bint", "ibn", "abu", "al", "el"}


def toks(s):
    return [t for t in _TOK.findall(s.lower()) if len(t) > 1]


class Index:
    def __init__(self, pages):
        self.chunks, self.post = [], defaultdict(list)
        for p in pages:
            L, seen = p["lines"], set()
            for i in range(len(L)):
                t = " ".join(L[max(0, i - 1):i + 2])
                if t in seen:
                    continue
                seen.add(t)
                tk = toks(t)
                c = Counter(tk)
                idx = len(self.chunks)
                self.chunks.append((p["url"], t, c, len(tk)))
                for w in c:
                    self.post[w].append(idx)
        self.N = len(self.chunks)
        self.avg = (sum(c[3] for c in self.chunks) / self.N) if self.N else 1

        self.idf = {
            w: math.log(1 + (self.N - len(ids) + .5) / (len(ids) + .5))
            for w, ids in self.post.items()
        }
        self.norm = [
            1.2 * (.25 + .75 * c[3] / (self.avg or 1))
            for c in self.chunks
        ]

    def search(self, terms, k=5):
        scores = Counter()
        for w, weight in Counter(terms).items():
            ids = self.post.get(w)
            if not ids:
                continue
            idf = self.idf[w]
            for i in ids:
                tf = self.chunks[i][2][w]
                scores[i] += weight * idf * tf * 2.2 / (tf + self.norm[i])
        return [(self.chunks[i], s) for i, s in scores.most_common(k)]


_IND_RX = {k: [re.compile(r"\b" + re.escape(kw.lower()) + r"\b") for kw in v["en"] + [v["label"]]] +
              [re.compile(re.escape(kw)) for kw in v["ar"]] for k, v in INDUSTRIES.items()}



_INDUSTRY_EXTRA = {
    "oil_gas": ("oilfield services", "petroleum products", "drilling services"),
    "construction": ("building contractor", "civil engineering", "building construction"),
    "real_estate": ("property management", "real estate brokerage", "property developer"),
    "banking_finance": ("commercial banking", "asset management", "wealth management"),
    "insurance": ("insurance broker", "insurance provider", "insurance brokerage"),
    "healthcare": ("medical center", "medical clinic", "healthcare provider"),
    "logistics": ("freight forwarding", "cargo services", "supply chain management"),
    "retail": ("wholesale distributor", "general trading", "retail stores"),
    "hospitality": ("hotel management", "travel agency", "resort management"),
    "technology": ("software development", "managed it services", "it consulting", "software solutions", "cybersecurity services", "web development"),
    "telecom": ("telecom operator", "mobile network operator", "telecommunication services"),
    "manufacturing": ("industrial manufacturing", "production facility", "steel manufacturer"),
    "education": ("educational institution", "training center", "private school"),
    "energy_utilities": ("solar energy solutions", "power generation", "water treatment"),
    "aviation": ("aircraft maintenance", "ground handling", "aviation services"),
    "automotive": ("car dealership", "vehicle maintenance", "automotive parts"),
    "food_beverage": ("food processing", "catering services", "food production"),
    "media_advertising": ("digital marketing agency", "media production", "advertising services"),
    "consulting_legal": ("legal services", "management consultancy", "business advisory", "regulatory compliance consulting"),
    "free_zones": ("free zone authority", "economic zone authority", "free trade zone")
}

def industry_fallback(text):
    low = text.lower()
    scores = {
        key: sum(
            bool(re.search(r"\b" + re.escape(word) + r"\b", low))
            for word in words
        )
        for key, words in _INDUSTRY_EXTRA.items()
    }
    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    if ranked[0][1] >= 2 and ranked[0][1] > ranked[1][1]:
        return ranked[0][0]
    return None


def technology_identity(text):
    low = text.lower()
    patterns = (
        r"\b(?:ai and big data analytics|artificial intelligence|ai technology|software development|software engineering|information technology|cybersecurity|it consulting)\s+(?:company|provider|firm)\b",
        r"\b(?:we are|is)\s+(?:an?\s+)?(?:leading\s+)?(?:ai|software|technology|cybersecurity)\s+(?:company|provider|firm)\b"
    )

    product_patterns = (
        r"\bai-native intranet\b",
        r"\bemployee experience platform\b",
        r"\b(?:designs|design|provides|provide)[^.!?]{0,100}\b(?:home and building automation|building automation systems)\b",
        r"\bai sales brain for real estate\b",
        r"\bai-powered (?:sales|communication|analytics|software) platform\b",
        r"\benterprise ai operating system\b"
    )
    return any(
        re.search(pattern, low)
        for pattern in patterns + product_patterns
    )



def detect_industry(text):
    if technology_identity(text):
        return "technology"

    """Best-matching industry key from the company's own text, or None when there is no clear signal."""
    low = text.lower()
    sc = {k: sum(min(len(rx.findall(low if rx.pattern.isascii() else text)), 6) for rx in rxs) for k, rxs in _IND_RX.items()}
    best = sorted(sc.items(), key=lambda kv: -kv[1])
    if best and best[0][1] >= 3 and (len(best) < 2 or best[0][1] > best[1][1]):
        return best[0][0]
    return industry_fallback(text)



# Distinct service phrases provide evidence even on short company pages.
_TECH_SERVICES = (
    "it infrastructure",
    "cloud computing",
    "cloud services",
    "cloud solutions",
    "cybersecurity",
    "cyber security",
    "software development",
    "managed it services",
    "it consulting",
    "network solutions",
    "system integration",
    "systems integration",
    "information technology",
    "it solutions",
    "enterprise software",
    "web development",
    "mobile app development",
    "software solutions",
    "software engineering",
    "application development",
    "network security",
    "it support",
    "it services",
    "data center solutions",
    "erp implementation",
    "custom software",
    "software consulting",
    "network infrastructure",
    "managed services"
)

def industry_evidence(text, wanted=None):
    low = text.lower()
    detected = detect_industry(text)
    if wanted == "technology":
        if technology_identity(text):
            return wanted, True

        direct_provider = (
            r"\b(?:has developed|we develop|we offer|we provide)"
            r"[^.!?]{0,100}\bsoftware solutions?\b"
        )
        if re.search(direct_provider, low):
            return wanted, True
        if re.search(r"\bit support and services\s+in\b", low):
            return wanted, True

        services = _TECH_SERVICES + (
            "banking software",
            "healthcare software",
            "hospital management systems",
            "digital banking platforms",
            "api management",
            "integration platform",
            "identity management"
        )

        provider = (
            r"\b(?:we (?:provide|offer|deliver|develop|build|design|"
            r"create|specialize in|specialise in)|"
            r"our (?:services|solutions|products) include|our expertise includes)\b"
        )

        consumer = (
            r"\b(?:uses?|using|adopted|implemented|"
            r"relies on|invests in)\b"
        )

        service_rx = r"\b(?:" + "|".join(
            re.escape(kw) for kw in services
        ) + r")\b"

        provider_evidence = bool(re.search(
            provider + r"(?:(?!\b(?:uses?|using|adopted|implemented)\b)[^.!?]){0,160}" + service_rx, low
        ))

        consumer_evidence = bool(re.search(
            consumer + r"[^.!?]{0,100}" + service_rx, low
        ))

        if provider_evidence:
            return wanted, True

        if consumer_evidence:
            return detected if detected != wanted else None, False

        hits = {
            kw for kw in services
            if re.search(r"\b" + re.escape(kw) + r"\b", low)
        }
        if len(hits) >= 3:
            return wanted, True

        return detected, detected == wanted

    if not wanted or detected == wanted:
        return detected, detected == wanted

    if wanted == "retail" and detected is None:
        phrases = ("wholesale distributor", "wholesale distribution", "general trading",
                   "retail stores", "retail outlets", "import and export", "product distribution",
                   "wholesale supplier", "consumer goods")
        if sum(bool(re.search(r"\b" + re.escape(kw) + r"\b", low)) for kw in phrases) >= 2:
            return wanted, True
    return detected, False

def build(crawl_out):
    return Index(crawl_out["pages"])


def assess(rec, crawl_out, index, min_score=60, wanted_industry=None):
    """-> dict(ok, score, reason, evidence, industry)"""
    domain = db.normalize_domain(rec["website_url"])
    name = wx.TITLE_PRE.sub("", rec["full_name"].strip())
    ntok = [t for t in toks(name) if t not in _SKIP] or toks(name)
    dtok = [t for t in toks(rec["designation"]) if t not in _SKIP and len(t) > 2]
    hits = index.search(ntok * 2 + dtok, k=8)
    best, best_key = None, (-1, -1)
    for (url, text, cnt, _), _s in hits:
        nf = sum(t in cnt for t in ntok) / max(1, len(ntok))
        df = (sum(t in cnt for t in dtok) / len(dtok)) if dtok else 0
        key = (round(nf, 2), round(df, 2))
        if key > best_key:
            best_key, best = key, (url, text)
    nf, df = best_key if best else (0, 0)
    parts, score = [], 0
    if nf >= 1:
        score += 35; parts.append("name ✓")
    elif nf >= .67:
        score += 20; parts.append("name partly")
    else:
        parts.append("name ✗")
    if nf >= .67 and df >= .6:
        score += 25; parts.append("title ✓")
    else:
        parts.append("title ✗")
    via = rec.get("via", "name")
    pts = {"card": 25, "name": 20, "name-weak": 8, "pattern": 4}.get(via, 0)
    score += pts; parts.append({"card": "e-mail in person's card", "name": "name in e-mail", "name-weak": "weak e-mail match",
                                "pattern": "e-mail inferred from company pattern"}.get(via, "e-mail ?"))
    cache = crawl_out.setdefault("_rag_cache", {})
    if "alltext" not in cache:
        cache["alltext"] = " ".join(
            " ".join(p["lines"])
            for p in crawl_out["pages"]
        ).lower()
    alltext = cache["alltext"]
    if via != "pattern" and rec["email"].lower() in alltext:
        score += 5
    ed = rec["email"].split("@")[1].lower()
    if wx.same_company_domain(ed, domain):
        score += 5
    else:
        score -= 40; parts.append("e-mail domain ≠ company")
    country_key = ("country", domain)
    if country_key not in cache:
        cache[country_key] = wx.country_evidence(domain, alltext)
    if cache[country_key][rec["country"]] >= 1:
        score += 5; parts.append("country ✓")
    industry_key = ("industry", wanted_industry)
    if industry_key not in cache:
        cache[industry_key] = industry_evidence(alltext, wanted_industry)
    det, industry_ok = cache[industry_key]
    if wanted_industry and industry_ok:
        score += 5; parts.append("industry ✓")
    score = max(0, min(100, score))
    ev = f"{best[0]} … {best[1][:230]}" if best else ""
    if best:
        date = next((p.get("page_date") for p in crawl_out["pages"] if p["url"] == best[0]), None)
        if date:
            ev = f"Page date: {date} | " + ev
    ok = score >= min_score and nf >= .67
    if ok:
        reason = f"score {score} ≥ {min_score} · " + " · ".join(parts)
    elif nf < .67:
        reason = f"name not found in the company's pages (score {score}) · " + " · ".join(parts)
    else:
        reason = f"score {score} < {min_score} · " + " · ".join(parts)
    return {"ok": ok, "score": score, "reason": reason, "evidence": ev, "industry": det}
