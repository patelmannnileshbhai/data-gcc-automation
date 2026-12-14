"""RAG-style retrieval over all collected data: query understanding -> filtered BM25 retrieval -> grounded extractive answer.
Fully local (SQLite FTS5). No generated text is invented: every line of the answer comes from stored rows."""
import re
from collections import Counter
from . import database as db
from .config import COUNTRIES, INDUSTRIES

_WORD = re.compile(r"[\w\u0600-\u06FF]+", re.U)
_FILLER = {"find", "show", "me", "all", "the", "of", "in", "at", "from", "for", "who", "is", "are", "list", "get", "contacts",
           "contact", "people", "person", "companies", "company", "with", "and", "a", "an", "to", "emails", "email", "give"}
_ALIASES = {"uae": "United Arab Emirates", "emirates": "United Arab Emirates", "dubai": "United Arab Emirates",
            "abu": "United Arab Emirates", "ksa": "Saudi Arabia", "saudi": "Saudi Arabia", "riyadh": "Saudi Arabia",
            "doha": "Qatar", "manama": "Bahrain", "muscat": "Oman"}


def understand(q):
    """Pull country / industry filters out of natural language; the rest become keyword terms."""
    low = q.lower()
    countries, industry = [], None
    for name, c in COUNTRIES.items():
        if name.lower() in low or c["ar"] in q:
            countries.append(name)
    for w in _WORD.findall(low):
        if w in _ALIASES and _ALIASES[w] not in countries:
            countries.append(_ALIASES[w])
    for k, v in INDUSTRIES.items():
        if v["label"].lower() in low or any(kw.lower() in low for kw in v["en"]) or any(kw in q for kw in v["ar"]):
            industry = k; break
    drop = {w for n in countries for w in n.lower().split()} | set(_ALIASES) | _FILLER
    if industry:
        drop |= {w for kw in INDUSTRIES[industry]["en"] + [INDUSTRIES[industry]["label"]] for w in kw.lower().split()}
    terms = [w for w in _WORD.findall(low) if w not in drop and len(w) > 1]
    return countries, industry, terms


def search(q, limit=25):
    q = (q or "").strip()
    if not q:
        return {"query": q, "filters": {}, "rows": [], "answer": "Type a question, e.g. “CFOs in Saudi construction” or a company name."}
    countries, industry, terms = understand(q)
    rows = []
    if terms:
        def tq(t):  # Arabic: also match the definite-article form (مدير -> المدير)
            return f'("{t}"* OR "ال{t}"*)' if re.match(r"[\u0600-\u06FF]", t) else f'"{t}"*'
        and_q = " AND ".join(tq(t) for t in terms)
        rows = db.fts_search(and_q, countries, industry, limit)
        if not rows:                                   # relax: any-term retrieval
            rows = db.fts_search(" OR ".join(tq(t) for t in terms), countries, industry, limit)
    else:                                              # filters only → newest matches
        rows = [r for r in db.recent(countries, industry, limit)]
    return {"query": q, "filters": {"countries": countries, "industry": industry, "terms": terms},
            "rows": rows, "answer": _answer(rows, countries, industry, terms)}


def _answer(rows, countries, industry, terms):
    if not rows:
        return "No matching verified contacts in the database yet. Run a batch to collect more."
    byc = Counter(r["country"] for r in rows)
    comp = Counter(r["company_name"] for r in rows).most_common(3)
    top = rows[0]
    s = f"{len(rows)} match{'es' if len(rows) != 1 else ''} across {len(byc)} countr{'ies' if len(byc) != 1 else 'y'} ("
    s += ", ".join(f"{k} {v}" for k, v in byc.most_common()) + "). "
    s += f"Best match: {top['full_name']}, {top['designation']} at {top['company_name']} ({top['country']}). "
    s += "Top companies: " + ", ".join(f"{n} ({c})" for n, c in comp) + "."
    return s
