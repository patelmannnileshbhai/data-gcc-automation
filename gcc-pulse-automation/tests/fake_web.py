"""A tiny fake internet for offline tests: maps URLs to canned HTML so the crawler/RAG/verifier can be exercised without network."""
import re

def cf_encode(email, key=0x42):
    return f"{key:02x}" + "".join(f"{ord(c) ^ key:02x}" for c in email)

PAGES = {
 # 1) team cards with mailto links in each card
 "https://acme-contracting.ae": """<html><head><title>Home | ACME Contracting LLC</title><meta property="og:site_name" content="ACME Contracting LLC"></head>
   <body><p>Construction and contracting company in Dubai. Tel +971 4 123 4567. We build construction projects, engineering contracting.</p>
   <a href="/leadership">Our Leadership</a><a href="/contact-us">Contact</a><footer>info@acme-contracting.ae</footer></body></html>""",
 "https://acme-contracting.ae/leadership": """<html><body><div class="team">
   <div class="card"><h3>Khalid Al-Mansoori</h3><p>Chief Executive Officer</p><a href="mailto:khalid.almansoori@acme-contracting.ae">Email</a></div>
   <div class="card"><h3>Sara Hassan</h3><p>Chief Financial Officer</p><a href="mailto:s.hassan@acme-contracting.ae">Email</a></div>
   <div class="card"><h3>Omar Bin Rashid</h3><p>Operations Director</p></div>
   <div class="card"><h3>Business Development</h3><p>Manager</p></div></div></body></html>""",
 # 2) .sa bank: names+titles, one person's e-mail visible → pattern inference for the others
 "https://bluebank.com.sa": """<html><head><title>BlueBank | Banking</title></head><body><p>Bank and financial services, investment banking in Riyadh. +966 11 555 0000 bank bank financial services</p><a href="/management">Management</a></body></html>""",
 "https://bluebank.com.sa/management": """<html><body>
   <div><h4>Ahmed Alharbi</h4><span>Managing Director</span><a href="mailto:ahmed.alharbi@bluebank.com.sa">ahmed.alharbi@bluebank.com.sa</a></div>
   <div><h4>Layla Nasser</h4><span>Head of Retail Banking</span></div>
   <div><h4>Yousef Qahtani</h4><span>Chief Risk Officer</span></div></body></html>""",
 # 3) only info@ — names can't be tied to e-mails
 "https://noemails.qa": """<html><body><p>Doha trading company +974 4400 0000</p><a href="/team">Team</a><p>Write to info@noemails.qa</p></body></html>""",
 "https://noemails.qa/team": """<html><body><h3>Fahad Thani</h3><p>General Manager</p><h3>Noor Khalid</h3><p>Sales Manager</p></body></html>""",
 # 4) no team page at all
 "https://empty.om": """<html><body><p>Welcome to our site. Muscat Oman. Contact sales@empty.om</p></body></html>""",
 # 6) parked
 "https://parked.ae": """<html><body>This domain is for sale. Buy this domain today.</body></html>""",
 # 7) Cloudflare-obfuscated e-mail
 "https://cfmail.ae": f"""<html><body><p>Abu Dhabi logistics freight shipping company +971 2 555 1111</p><a href="/team">Team</a></body></html>""",
 "https://cfmail.ae/team": f"""<html><body><div><h3>Rami Haddad</h3><p>Managing Director</p>
   <a href="/cdn-cgi/l/email-protection#{cf_encode('rami.haddad@cfmail.ae')}" class="__cf_email__" data-cfemail="{cf_encode('rami.haddad@cfmail.ae')}">[email&#160;protected]</a></div></body></html>""",
 # 8) Arabic page, utf-8 without declared charset header
 "https://arabic-co.sa": """<html><head><meta charset="utf-8"><title>شركة النور</title></head><body><p>شركة مقاولات وإنشاءات في الرياض السعودية +966 11 222 3333</p><a href="/team">الإدارة</a></body></html>""",
 "https://arabic-co.sa/team": """<html><body><div><h3>محمد العتيبي</h3><p>المدير العام</p><a href="mailto:mohammed@arabic-co.sa">mohammed@arabic-co.sa</a></div></body></html>""",
 # 9) e-mail on another domain (gmail) must never be accepted
 "https://gmailco.ae": """<html><body><p>Dubai +971 4 000 1111</p><a href="/team">Team</a></body></html>""",
 "https://gmailco.ae/team": """<html><body><div><h3>Tariq Aziz</h3><p>Owner</p><a href="mailto:tariq.aziz@gmail.com">mail</a></div></body></html>""",
 # 10) plain-text obfuscated e-mail "name [at] domain [dot] ae"
 "https://obf.ae": """<html><body><p>Sharjah hotel hospitality tourism +971 6 555 0000</p><a href="/about-us">About</a></body></html>""",
 "https://obf.ae/about-us": """<html><body><p>Meet the team</p><h3>Hind Salem</h3><p>General Manager</p><p>hind.salem [at] obf [dot] ae</p></body></html>""",
}

class Resp:
    def __init__(self, status=200, text="", ctype="text/html; charset=utf-8", enc="utf-8"):
        self.status_code, self.text, self.headers = status, text, {"content-type": ctype}
        self.content = text.encode(enc); self.apparent_encoding = enc; self.encoding = enc

def fake_get(url, *a, **k):
    base = url.split("?")[0].rstrip("/")
    if base.endswith("/robots.txt"):
        return Resp(404, "")
    if url.startswith("https://down.ae") or "down.ae" in url:
        raise ConnectionError("boom")
    if base in PAGES:
        return Resp(200, PAGES[base])
    return Resp(404, "<html>not found</html>")

MX = {"acme-contracting.ae", "bluebank.com.sa", "noemails.qa", "cfmail.ae", "arabic-co.sa", "obf.ae", "gmailco.ae", "gmail.com"}

def install():
    import requests
    from core import website_extractor as wx, verifier
    requests.get = fake_get
    wx.requests.get = fake_get
    verifier.mx_hosts = lambda d: ["mx." + d] if d in MX else []
    verifier.live_site = lambda u: True
