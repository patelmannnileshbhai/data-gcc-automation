"""Employee 2 — strict 6-column CSV / XLSX. No audit columns (source_url, industry, ids, RAG score) ever leak."""
import csv, io, os
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

COLUMNS = ["Name", "Email ID", "Designation", "Company Name", "Company Website URL", "Country Name"]
KEYS = ["full_name", "email", "designation", "company_name", "website_url", "country"]
EXPORT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "exports")


def _safe(v):
    """Stop spreadsheet formula injection (a cell starting with = + - @ would be executed by Excel)."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v

def _rows(rows):
    import time
    from . import settings as st, database as db, verifier

    valid_rows = []
    expiry = 30 * 24 * 60 * 60

    for r in rows:
        if db.is_blocked(r):
            continue

        if not st.get("allow_catch_all"):
            if r.get("verification_status") == "catch_all_unconfirmed":
                continue

        verified_at = r.get("verified_at") or 0

        if time.time() - verified_at >= expiry:
            try:
                ok, reason = verifier.verify(r)

                if not ok:
                    continue

                if reason == "catch_all_unconfirmed":
                    if not st.get("allow_catch_all"):
                        continue

                with db._lock:
                    c = db._c()
                    c.execute(
                        "UPDATE contacts SET verified_at=?, "
                        "verification_status=? WHERE id=?",
                        (time.time(), reason, r["id"])
                    )
                    c.commit()

            except Exception as exc:
                print("[REVERIFY]", str(exc))
                continue

        valid_rows.append(r)

    return [[_safe(r[k]) for k in KEYS] for r in valid_rows]

def to_csv(rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(COLUMNS)
    w.writerows(_rows(rows))
    return buf.getvalue().encode("utf-8-sig")  # BOM keeps Arabic names intact in Excel


def to_xlsx(rows):
    wb = Workbook(); ws = wb.active; ws.title = "Foritus GCC Pulse"
    ws.append(COLUMNS)
    for c in ws[1]:
        c.font = Font(bold=True, color="0A0F1F"); c.fill = PatternFill("solid", fgColor="2EF2C9"); c.alignment = Alignment(horizontal="center")
    for r in _rows(rows):
        ws.append(r)
    for col, w in zip("ABCDEF", (26, 38, 32, 32, 38, 24)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:F{max(2, ws.max_row)}"
    b = io.BytesIO(); wb.save(b); return b.getvalue()


def save_files(name, rows):
    """Write name.csv and name.xlsx into exports/. Returns the two paths."""
    os.makedirs(EXPORT_DIR, exist_ok=True)
    paths = []
    for ext, data in (("csv", to_csv(rows)), ("xlsx", to_xlsx(rows))):
        p = os.path.join(EXPORT_DIR, f"{name}.{ext}")
        with open(p, "wb") as f:
            f.write(data)
        paths.append(p)
    return paths
