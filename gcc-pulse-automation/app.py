"""Foritus GCC Pulse — Flask server (Employee 2) wired to the discovery worker (Employee 1)."""
import os, threading, time
from dotenv import load_dotenv
load_dotenv()
from flask import Flask, jsonify, render_template, request, Response
from core import database as db, exporter, verifier, settings as st
from core.config import COUNTRIES, INDUSTRIES, COUNTRY_NAMES, BROWSER_LABELS, ENGINE_LABELS
from core import discovery_engine as de, rag
from core.designations import PATTERNS

app = Flask(__name__)
VALID = {200, 400, 600, 800, 1000}
_stop = threading.Event()
_thread = None
_tlock = threading.Lock()


def _parse():
    d = request.get_json(silent=True) or {}
    try:
        size = int(d.get("size", 200))
    except (TypeError, ValueError):
        size = 0
    countries = [c for c in d.get("countries", []) if c in COUNTRIES] or COUNTRY_NAMES
    ind = d.get("industry", "all")
    return size, countries, (ind if ind in INDUSTRIES else "all")


def _size_ok(size):
    return size in VALID or (os.getenv("FORITUS_ANY_SIZE") == "1" and size > 0)


def _worker(size, countries, industry, tb=None, contact_mode="personal", designation="all"):
    run_id = db.get_state()["run_id"]
    try:
        if contact_mode == "company":
            count = de.run_discovery_job(countries, industry, size, _stop, time_budget=tb, contact_mode=contact_mode, designation=designation)
            db.set_state(found=min(count, size), message=f"Company run: {count} new contact channels; use Company contacts export", ended_at=time.time(), state="DONE")
            return
        have = db.count_available(countries, industry, designation)
        if (have < size or contact_mode == "both") and not _stop.is_set():
            db.set_state(message=f"{have} ready in database — collecting {size - have} more")
            de.run_discovery_job(countries, industry, max(1, size - have), _stop, time_budget=tb, contact_mode=contact_mode, designation=designation)
        bid, rows = db.cut_batch(size, countries, industry, designation)
        if rows:
            msg = f"Batch #{bid}: delivered {len(rows)} of {size} verified unique contacts"
            if len(rows) < size:
                msg += " · shortfall NOT padded with fake rows"
            if st.get("auto_export"):
                try:
                    paths = exporter.save_files(f"foritus_gcc_batch_{bid}", rows)
                    msg += " · saved " + " + ".join("exports/" + os.path.basename(p) for p in paths)
                except Exception as e:
                    msg += f" · auto-save failed: {e}"
        else:
            why = db.diagnose(run_id)
            if not why and not db.get_state()["scanned"]:
                why = db.get_state()["message"]
            msg = "No verified contacts were found — nothing exported (no padding)" + (f" · why: {why}" if why else "")
        if tb and time.time() - (db.get_state()["started_at"] or 0) >= tb:
            msg += f" · {tb}s time budget reached"
        db.set_state(batch_id=bid, message=msg, ended_at=time.time())
        if db.get_state()["state"] != "STOPPED":
            db.set_state(state="DONE")
    except Exception as e:  # never leave the UI stuck
        db.set_state(state="DONE", message=f"Run failed: {e}", ended_at=time.time())


def _warnings():
    w = []
    if not verifier.dns_available:
        w.append("dnspython is not installed, so MX checks are being skipped. Fix: pip install dnspython")
    if st.get("verify_mode") == "strict" and not verifier.port25_ok():
        w.append("Verification mode is “strict” but outbound port 25 is blocked on this network — every e-mail will be rejected as smtp_unreachable. Set the mode to auto or mx_only.")
    if st.get("browsers_enabled") and de.pool.disabled:
        w.append("Playwright browsers could not start (HTTP-only search is being used). Fix: playwright install chromium firefox webkit")
    return w


@app.get("/")
def index():
    return render_template("index.html", countries=COUNTRIES, industries=INDUSTRIES, browsers=BROWSER_LABELS, engines=ENGINE_LABELS)


@app.post("/api/start-run")
def start_run():
    global _thread
    size, countries, industry = _parse()
    if not _size_ok(size):
        return jsonify(error="size must be 200, 400, 600, 800 or 1000"), 400
    contact_mode = (request.get_json(silent=True) or {}).get("contact_mode", "personal")
    if contact_mode not in ("personal", "company", "both"):
        return jsonify(error="invalid contact mode"), 400
    designation = (request.get_json(silent=True) or {}).get("designation", "all")
    if not isinstance(designation, str) or designation not in ("all", *PATTERNS):
        return jsonify(error="invalid designation"), 400
    with _tlock:
        if (_thread is not None and _thread.is_alive()) or db.get_state()["state"] in ("RUNNING", "PAUSED"):
            return jsonify(error="A run is active or finalising; wait for it to finish."), 409
        _stop.clear()
        # Preserve scoped scan history across runs.
        db.begin_run(size, countries, industry)
        quick = bool((request.get_json(silent=True) or {}).get("quick"))
        tb = st.get("quick_seconds") if quick else None
        _thread = threading.Thread(target=_worker, args=(size, countries, industry, tb, contact_mode, designation), daemon=True)
        _thread.start()
    return jsonify(ok=True)


@app.post("/api/fetch-batch")
def fetch_batch():
    """Instant: stamp up to N already-verified unexported rows. No discovery, no padding."""
    size, countries, industry = _parse()
    if not _size_ok(size):
        return jsonify(error="invalid size"), 400
    if db.get_state()["state"] in ("RUNNING", "PAUSED"):
        return jsonify(error="a run is active"), 409
    designation = (request.get_json(silent=True) or {}).get("designation", "all")
    if not isinstance(designation, str) or designation not in ("all", *PATTERNS):
        return jsonify(error="invalid designation"), 400
    if (request.get_json(silent=True) or {}).get("contact_mode") == "company":
        return jsonify(error="Use Company contacts export for stored company contacts"), 400
    bid, rows = db.cut_batch(size, countries, industry, designation)
    if bid:
        msg = f"Batch #{bid}: {len(rows)} of {size} from database"
        if st.get("auto_export"):
            try:
                exporter.save_files(f"foritus_gcc_batch_{bid}", rows); msg += f" · saved exports/foritus_gcc_batch_{bid}.csv + .xlsx"
            except Exception:
                pass
        db.set_state(batch_id=bid, state="DONE", message=msg)
    return jsonify(batch_id=bid, delivered=len(rows), requested=size)


@app.post("/api/pause")
def pause():
    if db.get_state()["state"] == "RUNNING":
        db.set_state(state="PAUSED", message="Paused — progress is saved")
    return jsonify(ok=True)


@app.post("/api/resume")
def resume():
    if db.get_state()["state"] == "PAUSED":
        db.set_state(state="RUNNING", message="Resumed")
    return jsonify(ok=True)


@app.post("/api/stop")
def stop():
    if db.get_state()["state"] in ("RUNNING", "PAUSED"):
        _stop.set()
        db.set_state(state="STOPPED", message="Stopping… finalising what was verified")
    return jsonify(ok=True)


@app.get("/api/status")
def status():
    s = db.get_state()
    active = s["state"] in ("RUNNING", "PAUSED")
    cs = [c for c in (s["countries"] or "").split(",") if c] or COUNTRY_NAMES
    s["elapsed"] = int((s["ended_at"] if s["ended_at"] and not active else time.time()) - (s["started_at"] or time.time())) if s["started_at"] else 0
    if request.args.get("feed"):
        from core import company_contacts
        cr = company_contacts.rows()
        s["company_count"] = len(cr)
        s["company_rows"] = [[r[k] for k in ("company_name","country","industry","kind","value","source_url","status")] for r in cr[:100]]
        rows = db.recent(cs, s["industry"], 100) if active or not s["batch_id"] else db.batch_rows(s["batch_id"])[:100]
        s["rows"] = [[r["full_name"], r["email"], r["designation"], r["company_name"], r["website_url"], r["country"], r.get("verification_status") or "unknown"] for r in rows]
        s["scan_log"] = [[r["domain"], r["country"] or "—", r["outcome"], r["detail"], r["people"], r["emails"], r["saved"], r["rejected"]]
                         for r in db.recent_scans(s["run_id"], 80)]
        s["rejected_rows"] = [[r["full_name"], r["email"], r["designation"], r["company_name"], r["stage"], r["reason"],
                               "" if r["score"] is None else int(r["score"])] for r in db.recent_rejected(s["run_id"], 100)]
        s["summary"] = db.run_summary(s["run_id"])
    s["browsers"] = dict(de.pool.counts)
    s["browsers_disabled"] = de.pool.disabled
    s["browser_mode"] = de.pool.mode
    s["browsers_total"] = len([p for p in st.get("browser_profiles").split(",") if p])
    s["engines"] = de.engine_stats()
    s["engines_total"] = len([p for p in st.get("search_engines").split(",") if p])
    s["verify_mode"] = verifier.effective_mode()
    s["totals"] = db.totals()
    s["search_provider"] = next((n for n, k in (("Brave API", "brave_api_key"), ("Tavily", "tavily_api_key"), ("Exa", "exa_api_key"), ("SearXNG", "searxng_url")) if st.get(k)), "Web engines")
    s["default_size"] = int(st.get("default_size"))
    s["overview"] = db.overview()
    s["warnings"] = _warnings()
    s["rag"] = bool(st.get("rag_enabled"))
    return jsonify(s)


@app.get("/api/search")
def search():
    res = rag.search(request.args.get("q", ""), min(request.args.get("limit", 25, type=int), 100))
    res["rows"] = [[r["full_name"], r["email"], r["designation"], r["company_name"], r["website_url"], r["country"],
                    "exported" if r["exported_batch_id"] else "available"] for r in res["rows"]]
    return jsonify(res)


@app.get("/api/contacts")
def contacts():
    q, country, ind, status = (request.args.get(k) or None for k in ("q", "country", "industry", "status"))
    page = request.args.get("page", 1, type=int)
    if q:
        res = rag.search(q, 100)
        rows = [r for r in res["rows"] if (not country or r["country"] == country) and (not ind or r["industry"] == ind)
                and (not status or (status == "exported") == bool(r["exported_batch_id"]))]
        total, answer = len(rows), res["answer"]
    else:
        rows, total = db.contacts_page(country, ind, status, page)
        answer = ""
    out = [[r["full_name"], r["email"], r["designation"], r["company_name"], r["website_url"], r["country"],
            r.get("verification_status") or "unknown", r.get("rag_score") if r.get("rag_score") is not None else "—", r.get("evidence") or "—", "exported" if r["exported_batch_id"] else "available"] for r in rows]
    return jsonify(rows=out, total=total, page=page, per=50, answer=answer)


@app.get("/api/batches")
def batches():
    return jsonify(batches=db.batches_list())


@app.get("/api/dnc")
def dnc_get():
    return jsonify(items=db.dnc_list())


@app.post("/api/dnc")
def dnc_add():
    value = (request.get_json(silent=True) or {}).get("value", "")
    ok = sum(bool(db.dnc_add(v)) for v in value.splitlines() if v.strip())
    return (jsonify(ok=True) if ok else (jsonify(error="enter an email or a domain"), 400))


@app.delete("/api/dnc")
def dnc_del():
    db.dnc_remove((request.get_json(silent=True) or {}).get("value", ""))
    return jsonify(ok=True)


@app.get("/api/settings")
def settings_get():
    return jsonify(fields=st.public())


@app.post("/api/settings")
def settings_set():
    errs = st.update(request.get_json(silent=True) or {})
    return (jsonify(error="; ".join(errs)), 400) if errs else jsonify(ok=True)


@app.post("/api/settings/reset")
def settings_reset():
    st.reset()
    return jsonify(ok=True)


@app.post("/api/clear-cache")
def clear_cache():
    db.reset_cache()
    return jsonify(ok=True)


@app.get("/api/port25")
def port25():
    return jsonify(open=verifier.port25_ok(force=True))


@app.get("/api/export-csv")
def export():
    bid = request.args.get("batch_id", type=int) or db.get_state()["batch_id"] or db.latest_batch_id()
    rows = db.batch_rows(bid) if bid else []
    if not rows:
        return jsonify(error="no batch to export yet"), 404
    if request.args.get("format") == "xlsx":
        return Response(exporter.to_xlsx(rows), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f"attachment; filename=foritus_gcc_batch_{bid}.xlsx"})
    return Response(exporter.to_csv(rows), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=foritus_gcc_batch_{bid}.csv"})


@app.get("/api/export-all")
def export_all():
    """Every verified contact in the database (optionally filtered) as CSV or XLSX — available any time, no batch needed."""
    rows = db.all_contacts(request.args.get("status") or None, request.args.get("country") or None)
    if not rows:
        return jsonify(error="no verified contacts in the database yet"), 404
    if request.args.get("format") == "xlsx":
        return Response(exporter.to_xlsx(rows), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": "attachment; filename=foritus_gcc_all_verified.xlsx"})
    return Response(exporter.to_csv(rows), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=foritus_gcc_all_verified.csv"})


@app.post("/api/recheck-rejected")
def recheck_rejected():
    # One recent rejected candidate per request; retain the original audit record.
    designation = (request.get_json(silent=True) or {}).get("designation", "all")
    if not isinstance(designation, str) or designation not in ("all", *PATTERNS):
        return jsonify(error="invalid designation"), 400
    with _tlock:
        if (_thread is not None and _thread.is_alive()) or db.get_state()["state"] in ("RUNNING", "PAUSED"):
            return jsonify(error="Stop discovery and wait for it to finish first."), 409
        rows = db.recent_rejected(None, 500)
        rid = (request.get_json(silent=True) or {}).get("id")
        old = next((r for r in rows if r["id"] == rid), None)
        if not old:
            return jsonify(error="Rejected record not found."), 404
        try:
            domain = db.normalize_domain(old["website_url"] or "")
            country = old["country"]
            if not domain or country not in COUNTRIES or not de.domain_allowed(domain, country):
                return jsonify(error="Company scope cannot be confirmed."), 400
            res = de.wx.crawl(domain, country, None, infer_patterns=False, trust_hint=False)
            if not res["site_ok"] or res["country"] != country:
                return jsonify(result="still_rejected", reason="Website or country not confirmed")
            rec = next((r for r in res["recs"] if r["email"].lower() == old["email"].lower() and db.name_key(r["full_name"]) == db.name_key(old["full_name"])), None)
            if not rec:
                return jsonify(result="still_rejected", reason="Name and email not confirmed on current website")
            from core.country_guard import country_conflict
            conflict = country_conflict(rec)
            if conflict:
                return jsonify(result="still_rejected", reason=conflict)
            a = de.rag.assess(rec, res, de.rag.build(res), st.get("rag_min_score"), None)
            if not a["ok"]:
                return jsonify(result="still_rejected", reason=a["reason"])
            ok, why = verifier.verify(rec, site_checked=True)
            if not ok:
                return jsonify(result="still_rejected", reason=why)
            rec.update(rag_score=a["score"], evidence=a["evidence"], verification_status=why, verified_at=time.time())
            if a.get("industry"):
                rec["industry"] = a["industry"]
            return jsonify(result=db.save_verified_contact(rec), reason=why)
        except Exception as exc:
            app.logger.exception("Rejected contact recheck failed")
            return jsonify(error="Recheck failed; original rejection retained."), 500


@app.get("/api/rejected")
def rejected():
    """Audit list: every candidate that was auto-rejected, with the stage (rag / email) and the reason."""
    rows = db.recent_rejected(None, min(request.args.get("limit", 500, type=int), 5000))
    if request.args.get("format") == "csv":
        import csv, io
        b = io.StringIO(); w = csv.writer(b)
        w.writerow(["Name", "Email ID", "Designation", "Company Name", "Company Website URL", "Country Name", "Stage", "Reason", "RAG score"])
        w.writerows([[exporter._safe(r["full_name"]), exporter._safe(r["email"]), exporter._safe(r["designation"]), exporter._safe(r["company_name"]),
                      r["website_url"], r["country"], r["stage"], r["reason"], r["score"]] for r in rows])
        return Response(b.getvalue().encode("utf-8-sig"), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=foritus_gcc_rejected.csv"})
    return jsonify(rows=rows)


@app.get("/api/company-export")
def company_export():
    import csv, io
    from core import company_contacts
    keys = ("company_name","country","industry","kind","value","source_url","status")
    rows = company_contacts.rows()
    if request.args.get("format") == "xlsx":
        from openpyxl import Workbook
        w = Workbook(); ws = w.active; ws.append(keys)
        for r in rows: ws.append([exporter._safe(r[k]) for k in keys])
        b = io.BytesIO(); w.save(b)
        return Response(b.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition":"attachment; filename=company_contacts.xlsx"})
    b = io.StringIO(); w = csv.writer(b); w.writerow(keys)
    for r in rows: w.writerow([exporter._safe(r[k]) for k in keys])
    return Response(b.getvalue().encode("utf-8-sig"), mimetype="text/csv", headers={"Content-Disposition":"attachment; filename=company_contacts.csv"})
from core import outreach
from flask import render_template, jsonify


@app.get("/outreach")
def outreach_page():
    return render_template("outreach.html")


@app.get("/api/outreach/leads")
def outreach_leads():
    return jsonify(outreach.get_leads())


@app.post("/api/outreach/import")
def outreach_import():
    count = outreach.import_leads()
    return jsonify({
        "imported": count,
        "total": len(outreach.get_leads())
    })


from flask import request

@app.get("/api/outreach/drafts")
def outreach_drafts():
    return jsonify(outreach.get_drafts())


@app.post("/api/outreach/drafts")
def outreach_save_draft():
    data = request.get_json(silent=True) or {}

    try:
        draft_id = outreach.save_draft(
            int(data.get("lead_id")),
            str(data.get("subject") or ""),
            str(data.get("body") or "")
        )
        return jsonify({"success": True, "id": draft_id})
    except (ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400



@app.post("/api/outreach/review")
def outreach_review():
    data = request.get_json(silent=True) or {}

    try:
        outreach.review_draft(
            int(data.get("id")),
            data.get("action"),
            data.get("subject"),
            data.get("body")
        )
        return jsonify({"success": True})
    except (ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400



@app.get("/api/outreach/research")
def outreach_research():
    return jsonify(outreach.get_research())



@app.get("/api/outreach/send-queue")
def outreach_send_queue():
    return jsonify(outreach.get_send_queue())


@app.post("/api/outreach/send-test")
def outreach_send_test():
    data = request.get_json(silent=True) or {}

    try:
        result = outreach.simulate_send(int(data.get("id")))
        return jsonify(result)
    except (ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400



@app.get("/api/outreach/tracking")
def outreach_tracking():
    return jsonify(outreach.get_tracking())



@app.get("/api/outreach/replies")
def outreach_replies():
    return jsonify(outreach.get_replies())


@app.post("/api/outreach/replies")
def outreach_log_reply():
    data = request.get_json(silent=True) or {}

    try:
        reply_id = outreach.log_reply(
            int(data.get("delivery_id")),
            data.get("classification"),
            data.get("reply_text")
        )
        return jsonify({"success": True, "id": reply_id})
    except (ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400



@app.post("/api/outreach/ai-research")
def outreach_ai_research():
    from core.outreach_ai import generate_research

    data = request.get_json(silent=True) or {}

    try:
        lead_id = int(data.get("lead_id"))

        lead = next(
            (r for r in outreach.get_research()
             if r["id"] == lead_id),
            None
        )

        if not lead:
            return jsonify({"error": "Lead not found"}), 404

        summary = generate_research(lead)

        return jsonify({
            "success": True,
            "summary": summary,
            "provider": "Ollama"
        })

    except (ValueError, TypeError):
        return jsonify({"error": "Invalid lead ID"}), 400

    except Exception:
        return jsonify({
            "error": "AI generation failed. Check Ollama service."
        }), 503



@app.post("/api/outreach/ai-compose")
def outreach_ai_compose():
    from core.outreach_ai import generate_email

    data = request.get_json(silent=True) or {}

    try:
        lead_id = int(data.get("lead_id"))
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid lead ID"}), 400

    lead = next(
        (r for r in outreach.get_leads()
         if r["id"] == lead_id),
        None
    )

    if not lead:
        return jsonify({"error": "Lead not found"}), 404

    try:
        email = generate_email(lead)

        return jsonify({
            "success": True,
            "email": email,
            "provider": "Ollama"
        })

    except Exception:
        return jsonify({
            "error": "AI generation failed. Check Ollama service."
        }), 503



from core import outreach_settings


@app.get("/api/outreach/settings")
def outreach_settings_get():
    return jsonify({
        **outreach_settings.get_settings(),
        "modes": outreach_settings.get_modes()
    })


@app.post("/api/outreach/settings")
def outreach_settings_save():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Invalid settings"}), 400

    try:
        settings = outreach_settings.save_settings(data)
        return jsonify({
            "success": True,
            "settings": settings,
            "modes": outreach_settings.get_modes()
        })
    except (ValueError, TypeError, OverflowError) as e:
        return jsonify({"error": str(e)}), 400


@app.post("/api/outreach/settings/reset")
def outreach_settings_reset():
    return jsonify({
        "success": True,
        "settings": outreach_settings.reset_settings(),
        "modes": outreach_settings.get_modes()
    })


@app.post("/api/outreach/settings/models")
def outreach_settings_models():
    """Check an Ollama address and list the models installed there."""
    from core.outreach_ai import list_models

    data = request.get_json(silent=True) or {}

    try:
        url = outreach_settings.clean_url(
            data.get("ollama_url")
            or outreach_settings.get_settings()["ollama_url"]
        )
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400

    try:
        return jsonify({"ok": True, "models": list_models(url)})
    except Exception:
        return jsonify({
            "ok": False,
            "error": "Could not reach Ollama at " + url
        })


@app.post("/api/outreach/settings/preview")
def outreach_settings_preview():
    """Show the exact AI prompts the posted (unsaved) settings would produce."""
    from core.outreach_ai import SAMPLE_LEAD, email_prompt, research_prompt

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Invalid settings"}), 400

    try:
        settings = outreach_settings.build_settings(data)
    except (ValueError, TypeError, OverflowError) as e:
        return jsonify({"error": str(e)}), 400

    return jsonify({
        "email_prompt": email_prompt(SAMPLE_LEAD, settings),
        "research_prompt": research_prompt(SAMPLE_LEAD, settings)
    })


if __name__ == "__main__":
    db.get_state()   # open the database (applies migrations, clears any interrupted run)
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), threaded=True)
