"""Employee 2 — SQLite store with global dedup, batch stamping, job state, scan log and rejected list."""
import os, re, sqlite3, threading, time
from urllib.parse import urlparse
from .designations import matches

DB_PATH = os.getenv("FORITUS_DB") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "foritus_gcc.db")
_lock = threading.RLock()
_db = None
# Bump when crawler/extraction logic changes: old "already crawled" caches are cleared once so improved code re-scans those sites.
CRAWLER_VERSION = "8"

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  full_name TEXT NOT NULL, email TEXT NOT NULL UNIQUE, designation TEXT NOT NULL,
  company_name TEXT NOT NULL, website_url TEXT NOT NULL, domain TEXT NOT NULL,
  country TEXT NOT NULL, industry TEXT, source_url TEXT, name_key TEXT NOT NULL,
  created_at REAL NOT NULL, exported_batch_id INTEGER,
  UNIQUE(domain, name_key));
CREATE INDEX IF NOT EXISTS ix_pick ON contacts(exported_batch_id, country, industry);
CREATE TABLE IF NOT EXISTS export_batches(
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL, size_requested INTEGER,
  size_delivered INTEGER, countries TEXT, industry TEXT);
CREATE TABLE IF NOT EXISTS job_state(
  id INTEGER PRIMARY KEY CHECK(id=1), state TEXT DEFAULT 'IDLE', run_id INTEGER DEFAULT 0,
  message TEXT DEFAULT '', size INTEGER DEFAULT 0, target INTEGER DEFAULT 0, found INTEGER DEFAULT 0,
  scanned INTEGER DEFAULT 0, verified INTEGER DEFAULT 0, rejected INTEGER DEFAULT 0,
  duplicates INTEGER DEFAULT 0, started_at REAL, ended_at REAL, batch_id INTEGER,
  countries TEXT DEFAULT '', industry TEXT DEFAULT 'all');
CREATE VIRTUAL TABLE IF NOT EXISTS contacts_fts USING fts5(
  full_name, designation, company_name, domain, country, industry, content='contacts', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS contacts_ai AFTER INSERT ON contacts BEGIN
  INSERT INTO contacts_fts(rowid,full_name,designation,company_name,domain,country,industry)
  VALUES(new.id,new.full_name,new.designation,new.company_name,new.domain,new.country,coalesce(new.industry,'')); END;
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS dnc(value TEXT PRIMARY KEY, created_at REAL);
CREATE TABLE IF NOT EXISTS seen_domains(domain TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS scoped_scan_history(domain TEXT, scope TEXT, completed_at REAL, PRIMARY KEY(domain,scope));
CREATE TABLE IF NOT EXISTS website_retry(domain TEXT PRIMARY KEY, country TEXT, industry TEXT, trust INTEGER, attempts INTEGER, next_retry REAL);
CREATE TABLE IF NOT EXISTS queries_done(q TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS rejected(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, ts REAL, full_name TEXT, email TEXT, designation TEXT,
  company_name TEXT, website_url TEXT, country TEXT, stage TEXT, reason TEXT, score REAL, evidence TEXT);
CREATE INDEX IF NOT EXISTS ix_rej_run ON rejected(run_id, id);
CREATE TABLE IF NOT EXISTS scan_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, ts REAL, domain TEXT, country TEXT, outcome TEXT, detail TEXT,
  people INTEGER DEFAULT 0, emails INTEGER DEFAULT 0, candidates INTEGER DEFAULT 0, saved INTEGER DEFAULT 0, rejected INTEGER DEFAULT 0,
  pages INTEGER DEFAULT 0, ms INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_scan_run ON scan_log(run_id, id);
"""
_COUNTERS = {"scanned", "verified", "rejected", "duplicates", "found"}
_FIELDS = _COUNTERS | {"state", "message", "size", "target", "started_at", "ended_at", "batch_id", "countries", "industry"}

# Columns added after the first release — applied to existing databases automatically.
_ADD_COLS = {"contacts": [("rag_score", "REAL"), ("evidence", "TEXT"), ("email_via", "TEXT"), ("verification_status", "TEXT"), ("verified_at", "REAL")]}


def _migrate(c):
    for table, cols in _ADD_COLS.items():
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols:
            if name not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
    row = c.execute("SELECT value FROM settings WHERE key='_crawler_version'").fetchone()
    if not row or row[0] != CRAWLER_VERSION:
        c.execute("DELETE FROM seen_domains"); c.execute("DELETE FROM scoped_scan_history"); c.execute("DELETE FROM queries_done")
        c.execute("DELETE FROM settings WHERE key='quick_seconds' AND value IN ('10','5')")   # old default was too short to finish anything
        c.execute("DELETE FROM settings WHERE key='browser_profiles' AND value='chrome,edge,firefox,safari,opera,samsung,uc'")  # pick up the new browsers
        c.execute("INSERT INTO settings VALUES('_crawler_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (CRAWLER_VERSION,))
    # a server restart/crash while a run was active would otherwise leave the app "busy" forever
    c.execute("UPDATE job_state SET state='STOPPED', message='Previous run was interrupted (server restarted)', ended_at=COALESCE(ended_at, ?) "
              "WHERE state IN ('RUNNING','PAUSED')", (time.time(),))


def _c():
    global _db
    if _db is None:
        _db = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
        _db.row_factory = sqlite3.Row
        _db.create_function("dnc_match", 4, dnc_match)
        _db.create_function("designation_match", 2, matches)
        _db.execute("PRAGMA journal_mode=WAL")
        _db.execute("PRAGMA synchronous=NORMAL")
        _db.executescript(SCHEMA)
        _db.execute("INSERT OR IGNORE INTO job_state(id) VALUES(1)")
        _migrate(_db)
        _db.commit()
    return _db


def normalize_domain(url):
    u = url if "//" in url else "//" + url
    h = (urlparse(u).hostname or "").lower().strip(".")
    return h[4:] if h.startswith("www.") else h


def normalize_email(e):
    return e.strip().lower()


def name_key(n):
    return re.sub(r"[^\w]", "", n.lower())


REQUIRED = ("full_name", "email", "designation", "company_name", "website_url", "country")


def dnc_match(email, domain, company, value):
    email, domain, company = (str(x or '').strip().lower() for x in (email, domain, company))
    if value.startswith('company:'):
        return int(company == value[8:].strip())
    if '@' in value:
        return int(email == value)
    return int(any(h == value or h.endswith('.' + value) for h in (domain, email.rsplit('@', 1)[-1])))


def is_blocked(rec):
    with _lock:
        return any(dnc_match(rec.get('email'), normalize_domain(rec.get('website_url') or ''), rec.get('company_name'), v) for v in dnc_list())


def save_verified_contact(rec):
    """Handoff API from Employee 1. Returns 'saved' | 'duplicate' | 'invalid' | 'blocked'."""
    if not all(str(rec.get(k, "")).strip() for k in REQUIRED):
        return "invalid"
    with _lock:
        c = _c()
        if is_blocked(rec):
            return "blocked"
        try:
            c.execute("INSERT INTO contacts(full_name,email,designation,company_name,website_url,domain,country,"
                      "industry,source_url,name_key,created_at,rag_score,evidence,email_via,verification_status,verified_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (rec["full_name"].strip(), normalize_email(rec["email"]), rec["designation"].strip(),
                       rec["company_name"].strip(), rec["website_url"].strip(), normalize_domain(rec["website_url"]),
                       rec["country"], rec.get("industry"), rec.get("source_url"), name_key(rec["full_name"]), time.time(),
                       rec.get("rag_score"), (rec.get("evidence") or "")[:600], rec.get("via"), rec.get("verification_status"), rec.get("verified_at")))
            c.execute("UPDATE job_state SET verified=verified+1 WHERE id=1")
            c.commit()
            return "saved"
        except sqlite3.IntegrityError:
            c.execute("UPDATE job_state SET duplicates=duplicates+1 WHERE id=1")
            c.commit()
            return "duplicate"


def get_state():
    with _lock:
        return dict(_c().execute("SELECT * FROM job_state WHERE id=1").fetchone())


def set_state(**kw):
    kw = {k: v for k, v in kw.items() if k in _FIELDS}
    if not kw:
        return
    with _lock:
        c = _c()
        c.execute("UPDATE job_state SET " + ",".join(f"{k}=?" for k in kw) + " WHERE id=1", list(kw.values()))
        c.commit()


def bump(field, n=1):
    if field in _COUNTERS:
        with _lock:
            c = _c(); c.execute(f"UPDATE job_state SET {field}={field}+? WHERE id=1", (n,)); c.commit()


def begin_run(size, countries, industry):
    with _lock:
        c = _c()
        c.execute("UPDATE job_state SET state='RUNNING',run_id=run_id+1,message='Starting…',size=?,target=0,found=0,"
                  "scanned=0,verified=0,rejected=0,duplicates=0,started_at=?,ended_at=NULL,batch_id=NULL,countries=?,industry=? WHERE id=1",
                  (size, time.time(), ",".join(countries), industry))
        c.commit()


# ---- scan log + rejected list (what happened to every company / candidate) ----
def log_scan(run_id, domain, country, outcome, detail="", people=0, emails=0, candidates=0, saved=0, rejected=0, pages=0, ms=0):
    with _lock:
        c = _c()
        c.execute("INSERT INTO scan_log(run_id,ts,domain,country,outcome,detail,people,emails,candidates,saved,rejected,pages,ms) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (run_id, time.time(), domain, country, outcome, detail[:300], people, emails, candidates, saved, rejected, pages, ms))
        c.execute("DELETE FROM scan_log WHERE id < (SELECT MAX(id) FROM scan_log) - 3000")
        c.commit()


def add_rejected(run_id, rec, stage, reason, score=None, evidence=""):
    with _lock:
        c = _c()
        c.execute("INSERT INTO rejected(run_id,ts,full_name,email,designation,company_name,website_url,country,stage,reason,score,evidence) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (run_id, time.time(), rec.get("full_name"), rec.get("email"), rec.get("designation"), rec.get("company_name"),
                   rec.get("website_url"), rec.get("country"), stage, reason, score, (evidence or "")[:400]))
        c.execute("DELETE FROM rejected WHERE id < (SELECT MAX(id) FROM rejected) - 5000")
        c.commit()


def recent_scans(run_id, limit=60):
    with _lock:
        return [dict(r) for r in _c().execute("SELECT * FROM scan_log WHERE run_id=? ORDER BY id DESC LIMIT ?", (run_id, limit))]


def recent_rejected(run_id=None, limit=100):
    with _lock:
        if run_id:
            q, p = "SELECT * FROM rejected WHERE run_id=? ORDER BY id DESC LIMIT ?", (run_id, limit)
        else:
            q, p = "SELECT * FROM rejected ORDER BY id DESC LIMIT ?", (limit,)
        return [dict(r) for r in _c().execute(q, p)]


OUTCOME_TEXT = {
    "unreachable": "site could not be opened", "no_people": "no team / leadership names with job titles found",
    "no_emails": "names found but no company e-mail addresses on the site", "no_match": "names and e-mails found but none could be tied to a person",
    "country_unknown": "country could not be confirmed from the site", "rejected": "candidates found but all failed the checks",
    "contacts": "verified contacts saved", "duplicate": "contacts already in the database",
}


def run_summary(run_id):
    """Plain-English reason breakdown for one run (answers 'why is nothing verified?')."""
    with _lock:
        c = _c()
        outs = c.execute("SELECT outcome, COUNT(*) n FROM scan_log WHERE run_id=? GROUP BY outcome ORDER BY n DESC", (run_id,)).fetchall()
        rej = c.execute("SELECT COALESCE(stage,'')||': '||COALESCE(reason,'') r, COUNT(*) n FROM rejected WHERE run_id=? GROUP BY r ORDER BY n DESC LIMIT 6", (run_id,)).fetchall()
    return {"outcomes": [{"outcome": r["outcome"], "n": r["n"], "text": OUTCOME_TEXT.get(r["outcome"], r["outcome"])} for r in outs],
            "rejected": [{"reason": r["r"], "n": r["n"]} for r in rej]}


def diagnose(run_id):
    s = run_summary(run_id)
    parts = [f"{o['n']} × {o['text']}" for o in s["outcomes"] if o["outcome"] not in ("contacts",)]
    return "; ".join(parts[:4])


def _filter(countries, industry, designation="all"):
    from . import settings as st

    sql, p = "exported_batch_id IS NULL AND NOT EXISTS (SELECT 1 FROM dnc WHERE dnc_match(contacts.email, contacts.domain, contacts.company_name, dnc.value))", []

    if not st.get("allow_catch_all"):
        sql += " AND COALESCE(verification_status, '') != 'catch_all_unconfirmed'"

    if countries:
        sql += f" AND country IN ({','.join('?' * len(countries))})"
        p += list(countries)

    if industry and industry != "all":
        sql += " AND industry=?"
        p.append(industry)

    if designation != "all":
        sql += " AND designation_match(contacts.designation, ?)"
        p.append(designation)
    return sql, p


def count_available(countries, industry, designation="all"):
    sql, p = _filter(countries, industry, designation)
    with _lock:
        return _c().execute(f"SELECT COUNT(*) FROM contacts WHERE {sql}", p).fetchone()[0]


def cut_batch(size, countries, industry, designation="all"):
    """Stamp up to `size` real unexported rows. Never pads."""
    sql, p = _filter(countries, industry, designation)
    with _lock:
        c = _c()
        ids = [r[0] for r in c.execute(f"SELECT id FROM contacts WHERE {sql} ORDER BY id LIMIT ?", p + [size])]
        if not ids:
            return None, []
        bid = c.execute("INSERT INTO export_batches(created_at,size_requested,size_delivered,countries,industry) VALUES(?,?,?,?,?)",
                        (time.time(), size, len(ids), ",".join(countries), industry)).lastrowid
        c.execute(f"UPDATE contacts SET exported_batch_id=? WHERE id IN ({','.join('?' * len(ids))})", [bid] + ids)
        c.commit()
    return bid, batch_rows(bid)


def batch_rows(bid):
    with _lock:
        return [dict(r) for r in _c().execute("SELECT * FROM contacts WHERE exported_batch_id=? ORDER BY id", (bid,))]


def all_contacts(status=None, country=None):
    w, p = ["1=1"], []
    if country: w.append("country=?"); p.append(country)
    if status == "available": w.append("exported_batch_id IS NULL")
    if status == "exported": w.append("exported_batch_id IS NOT NULL")
    with _lock:
        return [dict(r) for r in _c().execute(f"SELECT * FROM contacts WHERE {' AND '.join(w)} ORDER BY id", p)]


def latest_batch_id():
    with _lock:
        return _c().execute("SELECT MAX(id) FROM export_batches").fetchone()[0]


def recent(countries, industry, limit=100):
    sql, p = _filter(countries, industry)
    with _lock:
        return [dict(r) for r in _c().execute(f"SELECT * FROM contacts WHERE {sql} ORDER BY id DESC LIMIT ?", p + [limit])]


def overview():
    with _lock:
        rows = _c().execute("SELECT country, SUM(exported_batch_id IS NULL) a, SUM(exported_batch_id IS NOT NULL) e FROM contacts GROUP BY country").fetchall()
    return {r["country"]: {"available": r["a"], "exported": r["e"]} for r in rows}


def queue_website_retry(d, country, industry, trust, attempts):
    with _lock:
        c = _c()
        c.execute("INSERT OR REPLACE INTO website_retry VALUES(?,?,?,?,?,?)", (d, country, industry, int(trust), attempts, time.time()+86400))
        c.execute("DELETE FROM seen_domains WHERE domain=?", (d,))
        c.commit()


def due_website_retries(countries, industry):
    with _lock:
        return [dict(r) for r in _c().execute("SELECT * FROM website_retry WHERE next_retry<=? ORDER BY next_retry", (time.time(),)) if r['country'] in countries and (not industry or r['industry']==industry)]


def clear_website_retry(d):
    with _lock:
        c = _c(); c.execute("DELETE FROM website_retry WHERE domain=?", (d,)); c.commit()


def recently_completed(d, scope, ttl=86400):
    with _lock:
        return _c().execute("SELECT 1 FROM scoped_scan_history WHERE domain=? AND scope=? AND completed_at>?", (d, scope, time.time()-ttl)).fetchone() is not None


def record_completed(d, scope):
    with _lock:
        c = _c()
        c.execute("DELETE FROM scoped_scan_history WHERE completed_at<=?", (time.time()-86400,))
        c.execute("INSERT OR REPLACE INTO scoped_scan_history VALUES(?,?,?)", (d, scope, time.time()))
        c.commit()


def claim_domain(d):
    with _lock:
        c = _c()
        if c.execute("SELECT 1 FROM website_retry WHERE domain=? AND next_retry>?", (d, time.time())).fetchone():
            return False
        cur = c.execute("INSERT OR IGNORE INTO seen_domains VALUES(?)", (d,)); c.commit(); return cur.rowcount == 1


def release_domain(d):
    with _lock:
        c = _c(); c.execute("DELETE FROM seen_domains WHERE domain=?", (d,)); c.commit()


def query_done(q):
    with _lock:
        return _c().execute("SELECT 1 FROM queries_done WHERE q=?", (q,)).fetchone() is not None


def mark_query(q):
    with _lock:
        c = _c(); c.execute("INSERT OR IGNORE INTO queries_done VALUES(?)", (q,)); c.commit()


def unmark_query(q):
    with _lock:
        c = _c(); c.execute("DELETE FROM queries_done WHERE q=?", (q,)); c.commit()


def fts_search(match, countries=None, industry=None, limit=25):
    """BM25-ranked retrieval over every stored contact (exported or not)."""
    sql = ("SELECT c.*, bm25(contacts_fts, 6,3,5,2,1,1) AS score FROM contacts_fts JOIN contacts c ON c.id=contacts_fts.rowid "
           "WHERE contacts_fts MATCH ?")
    p = [match]
    if countries:
        sql += f" AND c.country IN ({','.join('?' * len(countries))})"; p += list(countries)
    if industry:
        sql += " AND c.industry=?"; p.append(industry)
    sql += " ORDER BY score LIMIT ?"; p.append(limit)
    with _lock:
        try:
            return [dict(r) for r in _c().execute(sql, p)]
        except sqlite3.OperationalError:
            return []


def rebuild_fts():
    with _lock:
        c = _c(); c.execute("INSERT INTO contacts_fts(contacts_fts) VALUES('rebuild')"); c.commit()


# ---- settings / do-not-contact / listings ----
def kv_all():
    with _lock:
        return {r[0]: r[1] for r in _c().execute("SELECT key,value FROM settings")}


def kv_set(k, v):
    with _lock:
        c = _c(); c.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v))); c.commit()


def kv_clear():
    with _lock:
        c = _c(); c.execute("DELETE FROM settings WHERE key NOT LIKE '\\_%' ESCAPE '\\'"); c.commit()


def _dnc_norm(v):
    v = v.strip().lower().lstrip("@")
    return v if "@" in v or v.startswith("company:") else normalize_domain(v)


def dnc_list():
    with _lock:
        return [r[0] for r in _c().execute("SELECT value FROM dnc ORDER BY created_at DESC")]


def dnc_add(v):
    v = _dnc_norm(v)
    if not v or (not v.startswith("company:") and "." not in v) or v == "company:":
        return False
    with _lock:
        c = _c(); c.execute("INSERT OR IGNORE INTO dnc VALUES(?,?)", (v, time.time())); c.commit()
    return True


def dnc_remove(v):
    with _lock:
        c = _c(); c.execute("DELETE FROM dnc WHERE value=?", (_dnc_norm(v),)); c.commit()


def contacts_page(country=None, industry=None, status=None, page=1, per=50):
    w, p = ["1=1"], []
    if country: w.append("country=?"); p.append(country)
    if industry: w.append("industry=?"); p.append(industry)
    if status == "available": w.append("exported_batch_id IS NULL")
    if status == "exported": w.append("exported_batch_id IS NOT NULL")
    with _lock:
        c = _c(); cond = " AND ".join(w)
        total = c.execute(f"SELECT COUNT(*) FROM contacts WHERE {cond}", p).fetchone()[0]
        rows = [dict(r) for r in c.execute(f"SELECT * FROM contacts WHERE {cond} ORDER BY id DESC LIMIT ? OFFSET ?", p + [per, max(0, page - 1) * per])]
    return rows, total


def batches_list(limit=50):
    with _lock:
        return [dict(r) for r in _c().execute("SELECT * FROM export_batches ORDER BY id DESC LIMIT ?", (limit,))]


def totals():
    with _lock:
        c = _c()
        t, a = c.execute("SELECT COUNT(*), COALESCE(SUM(exported_batch_id IS NULL),0) FROM contacts").fetchone()
        b = c.execute("SELECT COUNT(*) FROM export_batches").fetchone()[0]
        d = c.execute("SELECT COUNT(*) FROM dnc").fetchone()[0]
    return {"contacts": t, "available": a, "exported": t - a, "batches": b, "dnc": d}


def reset_cache():
    with _lock:
        c = _c(); c.execute("DELETE FROM seen_domains"); c.execute("DELETE FROM scoped_scan_history"); c.execute("DELETE FROM queries_done"); c.commit()
