import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["FORITUS_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fake_web; fake_web.install()
from core import website_extractor as wx, rag_verify as rag, verifier, settings as st

def run(dom, hint=None, infer=False, ind=None):
    return wx.crawl(dom, hint, ind, render=None, infer_patterns=infer)

def show(dom, **kw):
    r = run(dom, **kw)
    print(f"\n== {dom}: reason={r['reason']!r} people={r['people']} emails={r['emails']} fetched={r['fetched']} country={r['country']}")
    for x in r["recs"]:
        print("   ", x["full_name"], "|", x["designation"], "|", x["email"], "|", x["via"])
    return r

fails = []
def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)

r = show("acme-contracting.ae", hint="United Arab Emirates")
emails = {x["email"] for x in r["recs"]}
check("khalid.almansoori@acme-contracting.ae" in emails, "card e-mail linked to CEO")
check("s.hassan@acme-contracting.ae" in emails, "card e-mail linked to CFO (s.hassan)")
check(all(x["full_name"] != "Business Development" for x in r["recs"]), "'Business Development' not mistaken for a person")
check(not any(x["email"] == "info@acme-contracting.ae" for x in r["recs"]), "info@ never assigned to a person")
check(r["company"] == "ACME Contracting LLC", "company name from og:site_name")

r = show("bluebank.com.sa", hint="Saudi Arabia")
check({x["email"] for x in r["recs"]} == {"ahmed.alharbi@bluebank.com.sa"}, "no pattern guessing when infer=off")
r = show("bluebank.com.sa", hint="Saudi Arabia", infer=True)
e = {x["full_name"]: (x["email"], x["via"]) for x in r["recs"]}
check(e.get("Layla Nasser") == ("layla.nasser@bluebank.com.sa", "pattern"), "pattern inference → layla.nasser@ (flagged via=pattern)")
check(e.get("Ahmed Alharbi", ("", ""))[1] in ("card", "name"), "real e-mail keeps its real via")

r = show("noemails.qa", hint="Qatar")
check(r["reason"] == "no_match", "only info@ → reason no_match (explained, not silent)")
r = show("empty.om", hint="Oman"); check(r["reason"] == "no_people", "no team → no_people")
r = show("down.ae"); check(r["reason"] == "unreachable", "dead site → unreachable")
r = show("parked.ae"); check(r["reason"] == "parked", "parked domain recognised")
r = show("cfmail.ae", hint="United Arab Emirates"); check(any(x["email"] == "rami.haddad@cfmail.ae" for x in r["recs"]), "Cloudflare-protected e-mail decoded")
r = show("arabic-co.sa", hint="Saudi Arabia"); check(any(x["full_name"] == "محمد العتيبي" for x in r["recs"]), "Arabic name + title + e-mail extracted")
r = show("gmailco.ae", hint="United Arab Emirates"); check(r["recs"] == [], "gmail.com address on a company site is rejected")
r = show("obf.ae", hint="United Arab Emirates"); check(any(x["email"] == "hind.salem@obf.ae" for x in r["recs"]), "'name [at] domain [dot] ae' decoded")

# ---- RAG gate ----
print("\n-- RAG --")
r = run("acme-contracting.ae", hint="United Arab Emirates", ind="construction")
idx = rag.build(r)
for rec in r["recs"]:
    a = rag.assess(rec, r, idx, 60, "construction"); print("  ", rec["full_name"], a["score"], a["ok"], "|", a["reason"][:90], "| ind:", a["industry"])
    check(a["ok"], f"RAG accepts real grounded contact {rec['full_name']}")
fake = dict(r["recs"][0], full_name="Zoltan Quimby", designation="Chief Technology Officer")
a = rag.assess(fake, r, idx, 60, None); check(not a["ok"], f"RAG rejects a name that is not on the site (score {a['score']}): {a['reason'][:60]}")
wrongdom = dict(r["recs"][0], email="khalid@other-company.com")
a = rag.assess(wrongdom, r, idx, 60, None); check(not a["ok"], "RAG rejects e-mail whose domain isn't the company's")
rb = run("bluebank.com.sa", hint="Saudi Arabia", infer=True); ib = rag.build(rb)
res = {x["full_name"]: rag.assess(x, rb, ib, 60, None) for x in rb["recs"]}
print("  bank:", {k: (v["score"], v["ok"]) for k, v in res.items()})
check(res["Ahmed Alharbi"]["ok"] and res["Layla Nasser"]["ok"], "grounded real + pattern contacts both pass default threshold; pattern scores lower")
check(res["Layla Nasser"]["score"] < res["Ahmed Alharbi"]["score"], "pattern-guess scores below real e-mail")
check(rag.detect_industry(" ".join(" ".join(p["lines"]) for p in rb["pages"]).lower()) == "banking_finance", "industry re-detected from text → banking_finance")

# ---- verifier ----
print("\n-- verifier --")
st.update({"verify_mode": "mx_only"})
check(verifier.verify({"email": "a.b@acme-contracting.ae", "website_url": "https://acme-contracting.ae"}, True)[0], "valid e-mail passes MX check")
check(verifier.verify({"email": "info@acme-contracting.ae", "website_url": "x"}, True) == (False, "role_account"), "role account rejected")
check(verifier.verify({"email": "a.b@nomx.ae", "website_url": "x"}, True) == (False, "no_mx"), "domain without MX rejected")
check(verifier.verify({"email": "bad@@x", "website_url": "x"}, True) == (False, "syntax"), "bad syntax rejected")
print("\nFAILED:" if fails else "\nALL PASSED", fails if fails else "")
sys.exit(1 if fails else 0)
