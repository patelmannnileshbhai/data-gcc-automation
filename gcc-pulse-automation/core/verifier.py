"""Employee 1 — quality gate: syntax, role filter, live HTTP 200, DNS MX, SMTP mailbox, catch-all."""
import random, re, smtplib, socket, string, time
import requests
from . import settings as st

try:
    import dns.resolver as _dns
    import dns.exception as _dnsx
except Exception:
    _dns = _dnsx = None

UA = {"User-Agent": "Mozilla/5.0 (compatible; ForitusPulse/1.0)"}
SYNTAX = re.compile(r"^[a-z0-9][a-z0-9._%+\-]{0,63}@(?:[a-z0-9\-]+\.)+[a-z]{2,24}$")
ROLE = re.compile(r"^(no-?reply|do-?not-?reply|info|admin|support|sales|contact|hello|office|mail|webmaster|postmaster|"
                  r"enquir(y|ies)|inquir(y|ies)|careers?|hr|jobs|marketing|billing|accounts?|help|service|abuse|press|media)$")
# ROLE_COUNTRY_V1
ROLE = re.compile(
    ROLE.pattern[:-1] +
    r"(?:[._-]?(?:uae|ksa|oman|iraq|kuwait|qatar|bahrain|saudi|dubai|abudhabi))?$",
    re.I
)
PARKED = re.compile(r"domain (is )?for sale|buy this domain|this domain (may be|is) (for sale|parked)|parked (free|domain)", re.I)
_site, _mx, _catch, _p25 = {}, {}, {}, [0, False]
dns_available = _dns is not None


def port25_ok(force=False):
    if force or time.time() - _p25[0] > 300:
        try:
            socket.create_connection(("gmail-smtp-in.l.google.com", 25), timeout=4).close(); _p25[1] = True
        except Exception:
            _p25[1] = False
        _p25[0] = time.time()
    return _p25[1]


def effective_mode():
    m = st.get("verify_mode")
    return ("strict" if port25_ok() else "mx_only") if m == "auto" else m


def live_site(url):
    cached = _site.get(url)

    if cached and time.time() - cached[1] < 86400:
        return cached[0]

    try:
        r = requests.get(
            url,
            headers=UA,
            timeout=8,
            allow_redirects=True
        )
        ok = r.status_code == 200 and not PARKED.search(r.text[:20000])
    except Exception:
        ok = False

    _site[url] = (ok, time.time())
    return ok


def mx_hosts(domain):
    cached = _mx.get(domain)

    if cached and time.time() - cached[1] < 86400:
        return cached[0]

    if not _dns:
        return []

    hosts, definite = [], False

    for _ in range(2):
        try:
            ans = _dns.resolve(domain, "MX", lifetime=6)

            hosts = [
                str(r.exchange).rstrip(".")
                for r in sorted(ans, key=lambda r: r.preference)
            ]

            hosts = [h for h in hosts if h]
            definite = True
            break

        except (_dns.NXDOMAIN, _dns.NoAnswer):
            definite = True
            break

        except Exception:
            continue

    if definite:
        _mx[domain] = (hosts, time.time())

    return hosts

def _rcpt(host, email):
    try:
        s = smtplib.SMTP(timeout=8)
        s.connect(host, 25); s.helo(st.get("smtp_helo")); s.mail(st.get("smtp_from"))
        code, _ = s.rcpt(email)
        try: s.quit()
        except Exception: pass
        return "ok" if code in (250, 251) else ("reject" if code == 550 else "temporary")
    except (socket.timeout, ConnectionError, OSError, smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError):
        return "unreachable"
    except smtplib.SMTPException:
        return "temporary"
def rcpt_with_retry(host, email):
    result = _rcpt(host, email)

    if result == "temporary":
        time.sleep(60)
        result = _rcpt(host, email)

    return result


def is_catch_all(domain, host):
    email = "".join(random.choices(string.ascii_lowercase, k=14)) + "@" + domain
    return rcpt_with_retry(host, email)


def verify(rec, site_checked=False):
    email = rec["email"].strip().lower()

    if not SYNTAX.match(email):
        return False, "syntax"

    local, domain = email.split("@")

    if ROLE.match(local):
        return False, "role_account"

    if not site_checked and not live_site(rec["website_url"]):
        return False, "site_not_live"

    hosts = mx_hosts(domain)

    if not hosts:
        return False, "no_mx"

    if effective_mode() == "mx_only":
        return True, "mx_ok"

    probe = is_catch_all(domain, hosts[0])

    if probe == "temporary":
        return False, "retry_required"

    if probe == "unreachable":
        return False, "smtp_unreachable"

    if probe == "ok":
        if st.get("allow_catch_all"):
            return True, "catch_all_unconfirmed"
        return False, "catch_all"

    result = rcpt_with_retry(hosts[0], email)

    return (True, "smtp_ok") if result == "ok" else (False, "mailbox_reject" if result == "reject" else "retry_required")
