# Foritus GCC Pulse — combined project (Employee 1 + Employee 2)

## Run
    python -m venv .venv && .venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
    pip install -r requirements.txt
    playwright install chromium firefox webkit
    copy .env.example .env                                  # macOS/Linux: cp
    python app.py                                           # http://127.0.0.1:5000

Upgrading from an older copy: replace the files, keep your `foritus_gcc.db`. It is migrated automatically and the old
"already crawled" cache is cleared once, so sites that returned nothing before are re-scanned with the improved crawler.

## What's new
- **Menu no longer moves** – the sidebar is pinned to the window; only the page content scrolls. Live updates no longer rebuild
  the page every second (no flicker, scroll position and clicks are kept).
- **Always see what happened** – Discover › Live feed has three tabs: *Verified*, *Rejected* (with the reason) and *Scan log*
  (one line per company: no team page / names but no e-mails / unreachable / parked / verified …).
- **RAG auto-verify / auto-reject** (`core/rag_verify.py`) – every candidate is checked against the company's own crawled pages
  (BM25 retrieval + evidence scoring: name on the site, job title next to it, e-mail tied to the person, e-mail domain, country,
  industry). Score ≥ threshold (Settings, default 60) = verified, else rejected with the reason. Industry is re-detected from the site text.
  It is a local retrieval check — it does not use an LLM and cannot confirm a mailbox exists; that is the e-mail check's job.
- **More search engines** – DuckDuckGo, DDG Lite, Bing, Yahoo, Brave Search, Startpage, Mojeek, Ecosia, Yandex, Ask. Each query goes to
  N engines in parallel (merged); an engine that blocks us is rested for 3 minutes automatically. Optional API keys still work.
- **More browsers** – Chrome, Edge, Firefox, Safari (WebKit), Opera, Brave, Vivaldi, Samsung, UC, iPhone, Pixel.
- **Better extraction** – team cards with mailto links, Cloudflare-protected e-mails, `[at]/[dot]` e-mails, Arabic pages (charset fix),
  names like "Mohammed bin Rashid", more team/leadership URLs, bot-blocked sites re-fetched through a browser, country from phone/city.
- **Optional e-mail pattern inference** – if one real `first.last@company` is on the site, other listed people get that pattern;
  kept only if the SMTP check passes (needs open port 25) unless you choose "always".
- **Files** – every batch is saved automatically to `exports/` as CSV **and** Excel; Overview / Contacts / Batches have
  "All verified → Excel / CSV" buttons, and a "Rejected list + reasons" CSV.
- **Bugs fixed** – run budget overshoot (a 10 s quick run took 58 s) · app stuck "busy" after a restart · transient DNS failure cached as
  "no MX" · silent "no MX" for everything when dnspython is missing (now a warning) · Arabic text garbled by wrong charset ·
  chips could lose clicks during refresh · spreadsheet formula injection in exports · quick-run default was 10 s (now 60 s).

## Why "scanned 17, verified 0, rejected 0" happened
"Rejected" only counts people who were found WITH an e-mail. Most company sites list names and job titles but only
`info@` — no personal e-mail — so nothing even reached the checks. The Scan log now says this per company.
Real yield depends on the sites; port 25 open (strict mode) and seed lists of smaller companies raise it most.

## Files
`core/database.py` SQLite · `core/discovery_engine.py` search/browsers/pipeline · `core/website_extractor.py` crawler ·
`core/rag_verify.py` RAG gate · `core/verifier.py` e-mail checks · `core/rag.py` contact search · `core/exporter.py` CSV/XLSX ·
`seeds/domains.txt` seed companies · `tests/` offline tests (`python tests/test_extract.py`, `python tests/test_e2e.py`).

## Notes
- `VERIFY_MODE=strict` needs outbound port 25 (often blocked at home/ISP/cloud) — use auto or mx_only there.
- Search engines change their HTML and block bots; if one stops working the others carry on. API keys are the most stable.
- Respect UAE/KSA/Qatar data-protection and anti-spam rules for outreach; include opt-outs.
