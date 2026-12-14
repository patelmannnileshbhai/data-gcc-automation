import sqlite3
from contextlib import closing
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "foritus_gcc.db"


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_outreach():
    with closing(connect()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS outreach_leads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                designation TEXT,
                company_name TEXT,
                website_url TEXT,
                country TEXT,
                industry TEXT,
                source_url TEXT,
                status TEXT DEFAULT 'New',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()


def import_leads():
    init_outreach()

    with closing(connect()) as conn:
        before = conn.total_changes

        conn.execute("""
            INSERT OR IGNORE INTO outreach_leads (
                full_name, email, designation,
                company_name, website_url,
                country, industry, source_url
            )
            SELECT full_name, LOWER(TRIM(email)), designation,
                   company_name, website_url,
                   country, industry, source_url
            FROM contacts
            WHERE email IS NOT NULL
              AND TRIM(email) != ''
        """)

        conn.execute("""
            INSERT OR IGNORE INTO outreach_leads (
                full_name, email, designation,
                company_name, website_url,
                country, industry, source_url
            )
            SELECT '', LOWER(TRIM(value)), 'Company Contact',
                   company_name, website_url,
                   country, industry, source_url
            FROM company_contacts
            WHERE kind = 'email'
              AND value IS NOT NULL
              AND TRIM(value) != ''
        """)

        imported = conn.total_changes - before
        conn.commit()
        return imported


def get_leads():
    init_outreach()

    with closing(connect()) as conn:
        rows = conn.execute("""
            SELECT * FROM outreach_leads
            ORDER BY id DESC
        """).fetchall()

        return [dict(row) for row in rows]


def init_drafts():
    init_outreach()
    with closing(connect()) as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS outreach_drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lead_id INTEGER NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                status TEXT DEFAULT 'Draft',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (lead_id)
                    REFERENCES outreach_leads(id)
            )
        ''')
        conn.commit()


def save_draft(lead_id, subject, body):
    init_drafts()
    subject = subject.strip()
    body = body.strip()

    if not subject or not body:
        raise ValueError("Subject and message are required")

    with closing(connect()) as conn:
        lead = conn.execute(
            "SELECT id FROM outreach_leads WHERE id = ?",
            (lead_id,)
        ).fetchone()

        if not lead:
            raise ValueError("Lead not found")

        cur = conn.execute(
            "INSERT INTO outreach_drafts (lead_id, subject, body) VALUES (?, ?, ?)",
            (lead_id, subject, body)
        )
        conn.commit()
        return cur.lastrowid


def get_drafts():
    init_drafts()
    with closing(connect()) as conn:
        rows = conn.execute('''
            SELECT d.*, l.email, l.full_name, l.company_name
            FROM outreach_drafts d
            JOIN outreach_leads l ON l.id = d.lead_id
            ORDER BY d.id DESC
        ''').fetchall()
        return [dict(row) for row in rows]



def review_draft(draft_id, action, subject=None, body=None):
    from . import database as db

    if action not in ("approve", "reject", "edit"):
        raise ValueError("Invalid review action")

    init_drafts()

    with closing(connect()) as conn:
        row = conn.execute("""
            SELECT d.*, l.email, l.website_url, l.company_name
            FROM outreach_drafts d
            JOIN outreach_leads l ON l.id = d.lead_id
            WHERE d.id = ?
        """, (draft_id,)).fetchone()

        if not row:
            raise ValueError("Draft not found")

        if row["status"] not in ("Draft", "Approved", "Rejected"):
            raise ValueError("Draft cannot be modified")

        if action == "approve":
            if db.is_blocked(dict(row)):
                raise ValueError("Recipient is blocked by DNC")

            conn.execute(
                "UPDATE outreach_drafts SET status = ? WHERE id = ?",
                ("Approved", draft_id)
            )

        elif action == "reject":
            conn.execute(
                "UPDATE outreach_drafts SET status = ? WHERE id = ?",
                ("Rejected", draft_id)
            )

        elif action == "edit":
            subject = (subject or "").strip()
            body = (body or "").strip()

            if not subject or not body:
                raise ValueError("Subject and message are required")

            conn.execute("""
                UPDATE outreach_drafts
                SET subject = ?, body = ?, status = 'Draft'
                WHERE id = ?
            """, (subject, body, draft_id))

        conn.commit()
        return True



def get_research():
    init_outreach()

    with closing(connect()) as conn:
        rows = conn.execute("""
            SELECT l.*,
                   c.rag_score,
                   c.evidence,
                   COALESCE(
                       c.verification_status,
                       cc.status,
                       'Unknown'
                   ) AS verification_status
            FROM outreach_leads l
            LEFT JOIN contacts c ON c.id = (
                SELECT id FROM contacts
                WHERE LOWER(TRIM(email)) = l.email
                ORDER BY verified_at DESC, id DESC
                LIMIT 1
            )
            LEFT JOIN company_contacts cc ON cc.id = (
                SELECT id FROM company_contacts
                WHERE kind = 'email'
                AND LOWER(TRIM(value)) = l.email
                ORDER BY id DESC
                LIMIT 1
            )
            ORDER BY l.id DESC
        """).fetchall()

        return [dict(row) for row in rows]



def get_send_queue():
    return [
        d for d in get_drafts()
        if d["status"] == "Approved"
    ]


def simulate_send(draft_id):
    from . import database as db
    from .outreach_settings import get_settings

    mode = get_settings()["mode"]

    if mode == "review":
        raise ValueError(
            "Sending is switched off in Review-only mode. "
            "Change the delivery mode in Outreach Settings."
        )

    if mode != "test":
        raise ValueError("Live delivery is not available yet")

    init_drafts()

    with closing(connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")

        row = conn.execute("""
            SELECT d.*, l.email, l.website_url, l.company_name
            FROM outreach_drafts d
            JOIN outreach_leads l ON l.id = d.lead_id
            WHERE d.id = ?
        """, (draft_id,)).fetchone()

        if not row:
            raise ValueError("Draft not found")

        if row["status"] != "Approved":
            raise ValueError("Only approved drafts can be tested")

        if db.is_blocked(dict(row)):
            raise ValueError("Recipient blocked by DNC")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS outreach_delivery (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                draft_id INTEGER NOT NULL UNIQUE,
                status TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.execute("""
            INSERT INTO outreach_delivery (draft_id, status)
            VALUES (?, 'Simulated')
        """, (draft_id,))

        conn.execute("""
            UPDATE outreach_drafts
            SET status = 'Simulated'
            WHERE id = ?
        """, (draft_id,))

        conn.commit()

        return {"status": "Simulated", "email_sent": False}



def get_tracking():
    init_drafts()

    with closing(connect()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS outreach_delivery (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                draft_id INTEGER NOT NULL UNIQUE,
                status TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.commit()

        rows = conn.execute("""
            SELECT t.id,
                   t.draft_id,
                   t.status,
                   t.created_at,
                   d.subject,
                   d.body,
                   l.email,
                   l.full_name,
                   l.company_name
            FROM outreach_delivery t
            JOIN outreach_drafts d ON d.id = t.draft_id
            JOIN outreach_leads l ON l.id = d.lead_id
            ORDER BY t.id DESC
        """).fetchall()

        return [dict(row) for row in rows]



def init_replies():
    get_tracking()

    with closing(connect()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS outreach_replies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                delivery_id INTEGER NOT NULL,
                classification TEXT NOT NULL,
                reply_text TEXT NOT NULL,
                is_test INTEGER NOT NULL DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()


def log_reply(delivery_id, classification, reply_text):
    init_replies()

    allowed = (
        "Interested",
        "Not Interested",
        "Follow-up Required",
        "Unsubscribe",
        "Other"
    )

    if classification not in allowed:
        raise ValueError("Invalid classification")

    reply_text = (reply_text or "").strip()

    if not reply_text:
        raise ValueError("Reply text is required")

    with closing(connect()) as conn:
        row = conn.execute("""
            SELECT id, status FROM outreach_delivery
            WHERE id = ?
        """, (delivery_id,)).fetchone()

        if not row:
            raise ValueError("Delivery record not found")

        if row["status"] != "Simulated":
            raise ValueError("Only test replies are supported")

        cur = conn.execute("""
            INSERT INTO outreach_replies
            (delivery_id, classification, reply_text, is_test)
            VALUES (?, ?, ?, 1)
        """, (delivery_id, classification, reply_text))

        conn.commit()
        return cur.lastrowid


def get_replies():
    init_replies()

    with closing(connect()) as conn:
        rows = conn.execute("""
            SELECT r.*, l.company_name, l.email, d.subject
            FROM outreach_replies r
            JOIN outreach_delivery t ON t.id = r.delivery_id
            JOIN outreach_drafts d ON d.id = t.draft_id
            JOIN outreach_leads l ON l.id = d.lead_id
            ORDER BY r.id DESC
        """).fetchall()

        return [dict(row) for row in rows]
