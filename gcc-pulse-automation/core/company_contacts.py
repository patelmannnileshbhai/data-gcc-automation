"""Separate public organization contacts; never attribute them to a person."""
import re, time
from . import database as db
from .config import COUNTRIES

PUBLIC = re.compile(r'^(info|sales|contact|hello|office|support|enquiries|enquiry|inquiries|inquiry|reception|customerservice|customer.service|helpdesk)$', re.I)

def phone_number(raw, country):
    raw = raw.strip()
    if not re.fullmatch(r'(?:\+|00)[\d ()-]+', raw):
        return None
    digits = re.sub(r'\D', '', raw)
    if raw.startswith('00'): digits = digits[2:]
    prefix = str(COUNTRIES[country]['phone'])
    if digits.startswith(prefix) and len(digits) - len(prefix) in (8, 9):
        return '+' + digits
    return None

def _table(c):
    c.execute('''CREATE TABLE IF NOT EXISTS company_contacts(
        id INTEGER PRIMARY KEY, company_name TEXT, website_url TEXT, country TEXT,
        industry TEXT, kind TEXT, value TEXT, source_url TEXT, status TEXT,
        created_at REAL, UNIQUE(website_url,country,kind,value))''')

def save(rec):
    with db._lock:
        c = db._c(); _table(c)
        if db.is_blocked(dict(rec, email=rec['value'] if rec['kind']=='email' else '')): return False
        cur = c.execute('INSERT OR IGNORE INTO company_contacts(company_name,website_url,country,industry,kind,value,source_url,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
            tuple(rec[k] for k in ('company_name','website_url','country','industry','kind','value','source_url','status'))+(time.time(),))
        c.commit(); return cur.rowcount == 1

def rows():
    with db._lock:
        c=db._c(); _table(c)
        return [dict(r) for r in c.execute('SELECT * FROM company_contacts ORDER BY id DESC') if not db.is_blocked(dict(r,email=r['value'] if r['kind']=='email' else ''))]

def collect(res, industry):
    from . import verifier
    from urllib.parse import urlparse
    country=res['country']; n=0
    if country not in COUNTRIES: return 0
    base=dict(company_name=res['company'],website_url=res['origin'],country=country,industry=industry or 'Unclassified')
    for email, urls in res.get('public_emails', {}).items():
        host = (urlparse(res["origin"]).hostname or "").removeprefix("www.")
        ed = email.rsplit("@", 1)[-1]
        if not (ed == host or ed.endswith("." + host) or host.endswith("." + ed)): continue
        if PUBLIC.fullmatch(email.split('@')[0]) and verifier.SYNTAX.fullmatch(email) and verifier.mx_hosts(email.split('@')[1]):
            n+=save(dict(base,kind='email',value=email,source_url=sorted(urls)[0],status='MX only; mailbox unconfirmed'))
    for raw,url in res.get('public_phones', []):
        number=phone_number(raw,country)
        if number: n+=save(dict(base,kind='phone',value=number,source_url=url,status='Published business contact; not called'))
    return n
