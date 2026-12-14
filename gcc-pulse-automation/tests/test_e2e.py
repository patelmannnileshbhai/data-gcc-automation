"""End-to-end: Flask API → discovery pipeline → RAG gate → verifier → DB → batch → CSV/XLSX, on the fake internet."""
import io, os, sys, tempfile, time, glob
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT); sys.path.insert(0, HERE)
os.environ["FORITUS_DB"] = os.path.join(tempfile.mkdtemp(), "e2e.db")
import fake_web; fake_web.install()
import app as A
from core import discovery_engine as de, exporter, settings as st, database as db
import openpyxl

fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

DOMS = ["acme-contracting.ae", "bluebank.com.sa", "noemails.qa", "empty.om", "down.ae", "parked.ae", "cfmail.ae", "arabic-co.sa", "gmailco.ae", "obf.ae"]
de.search = lambda q: list(DOMS)
exporter.EXPORT_DIR = tempfile.mkdtemp()
st.update({"verify_mode": "mx_only", "infer_emails": "off", "browsers_enabled": False, "workers": 8, "search_parallel": 2})
c = A.app.test_client()

r = c.post("/api/start-run", json={"size": 200, "countries": [], "industry": "all"}); check(r.status_code == 200, "start-run accepted")
r2 = c.post("/api/start-run", json={"size": 200}); check(r2.status_code == 409, "second start while running → 409")
t0 = time.time()
while time.time() - t0 < 90:
    s = c.get("/api/status?feed=1").get_json()
    if s["state"] not in ("RUNNING", "PAUSED"): break
    time.sleep(0.5)
print("state:", s["state"], "| elapsed", s["elapsed"], "s |", s["message"])
print("telemetry: scanned", s["scanned"], "verified", s["verified"], "rejected", s["rejected"], "dups", s["duplicates"])
check(s["state"] == "DONE", "run finished (not stuck)")
check(s["verified"] >= 5, f"verified contacts saved ({s['verified']})")
check(s["scanned"] >= 8, f"companies scanned ({s['scanned']})")
print("scan log:"); [print("   ", r_[:4]) for r_ in s["scan_log"][:12]]
outs = {r_[2] for r_ in s["scan_log"]}
check({"contacts", "no_people", "no_match", "unreachable", "parked"} <= outs, f"every outcome explained in scan log: {sorted(outs)}")
check(s["summary"]["outcomes"], "summary available for 'why' line")
check("saved exports/" in s["message"], "auto-saved CSV + XLSX announced")
files = sorted(os.listdir(exporter.EXPORT_DIR)); print("exports:", files)
check(len(files) == 2, "csv + xlsx written to exports/")
rows = s["rows"]; print("verified rows:"); [print("   ", r_) for r_ in rows]
check(all(len(r_) == 6 for r_ in rows), "feed rows have exactly 6 columns")
check(not any("gmail" in r_[1] for r_ in rows), "no gmail e-mail slipped in")
check(not any(r_[1].startswith("info@") for r_ in rows), "no role accounts slipped in")

bid = s["batch_id"]
csv_ = c.get(f"/api/export-csv?batch_id={bid}&format=csv"); text = csv_.data.decode("utf-8-sig")
print(text.splitlines()[0]); check(text.splitlines()[0] == "Name,Email ID,Designation,Company Name,Company Website URL,Country Name", "CSV header = exactly the 6 spec columns")
check(any("محمد" in l for l in text.splitlines()), "Arabic name intact in CSV")
x = c.get(f"/api/export-csv?batch_id={bid}&format=xlsx"); wb = openpyxl.load_workbook(io.BytesIO(x.data)); ws = wb.active
check([c_.value for c_ in ws[1]] == exporter.COLUMNS and ws.max_row == len(rows) + 1, f"XLSX opens, {ws.max_row-1} data rows")
check(c.get("/api/export-all?format=xlsx").status_code == 200, "export-all xlsx works")
rej = c.get("/api/rejected").get_json()["rows"]; print("rejected:", [(r_["full_name"], r_["stage"], r_["reason"][:50]) for r_ in rej])
check(c.get("/api/rejected?format=csv").status_code == 200, "rejected csv works")

# second run: contacts already exported → must not be re-delivered, domains not re-crawled
r = c.post("/api/start-run", json={"size": 200, "countries": []}); time.sleep(0.5)
while c.get("/api/status").get_json()["state"] in ("RUNNING", "PAUSED"): time.sleep(0.3)
s2 = c.get("/api/status?feed=1").get_json(); print("run2:", s2["message"])
check("No verified contacts" in s2["message"], "run 2: nothing new → honest message, no padding")
check("why:" in s2["message"] or s2["scanned"] == 0, "run 2 message explains why")

# stop works promptly & state recovers
db.set_state(state="IDLE")
de.search = lambda q: (time.sleep(5), [])[1]
c.post("/api/start-run", json={"size": 200}); time.sleep(1); t = time.time(); c.post("/api/stop")
while c.get("/api/status").get_json()["state"] in ("RUNNING", "PAUSED"): time.sleep(0.2)
check(time.time() - t < 3, f"stop is prompt ({time.time()-t:.1f}s) even while searches are in flight")
# time budget respected
db.set_state(state="IDLE")
t = time.time(); c.post("/api/start-run", json={"size": 200, "quick": True}); st.update({"quick_seconds": 5})
c.post("/api/stop"); 
db.set_state(state="IDLE")
st.update({"quick_seconds": 5}); t = time.time(); c.post("/api/start-run", json={"size": 400, "quick": True})
while c.get("/api/status").get_json()["state"] in ("RUNNING", "PAUSED"): time.sleep(0.2)
check(time.time() - t < 9, f"quick run of 5 s ended in {time.time()-t:.1f}s (budget respected, no 58 s overshoot)")
print("\nFAILED:" if fails else "\nALL PASSED", fails if fails else "")
sys.exit(1 if fails else 0)
