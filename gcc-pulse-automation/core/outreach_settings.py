import json
import re
from contextlib import closing
from urllib.parse import urlparse
from core.outreach import connect

TONES = ("professional", "friendly", "formal", "concise", "consultative")

# Flip this to True when real SMTP delivery has been built and tested.
# Until then the Live mode is listed in Settings but cannot be selected.
LIVE_DELIVERY_AVAILABLE = False

DEFAULTS = {
    # Delivery mode (see get_modes)
    "mode": "test",
    # AI engine
    "provider": "ollama",
    "ollama_url": "http://127.0.0.1:11434",
    "model": "llama3.2:latest",
    "temperature": 0.2,
    "max_tokens": 250,
    "timeout": 120,
    # Email writing
    "company_name": "ForITus Solutions Pvt Ltd",
    "tone": "professional",
    "email_max_words": 100,
    "research_max_words": 80,
    "extra_instructions": "",
    # Delivery (stored configuration only: live sending is not implemented)
    "smtp_host": "",
    "smtp_port": 587,
    "sender_name": "",
    "sender_email": "",
    "reply_to": "",
    # Derived from "mode": True unless the mode is live.
    "test_mode": True,
    # Safety rules: locked on. Approval is built into the workflow and the
    # do-not-contact and duplicate checks run on every send.
    "approval_required": True,
    "dnc_enabled": True,
    "duplicate_protection": True,
}

LOCKED = ("approval_required", "dnc_enabled", "duplicate_protection")
DERIVED = ("test_mode",)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def get_modes():
    """Delivery modes, in display order. The UI is drawn from this list."""
    return [
        {
            "id": "test",
            "label": "Test mode",
            "short": "Test",
            "delivery": "Simulated",
            "tag": "Safe",
            "sends": True,
            "summary": "Practise the full workflow. Sends are simulated and recorded.",
            "effects": [
                "Drafts must be approved before a send",
                "Send creates a simulated delivery record",
                "No email leaves this computer",
                "Replies are logged by hand as test replies",
            ],
            "available": True,
            "reason": "",
        },
        {
            "id": "review",
            "label": "Review only",
            "short": "Review only",
            "delivery": "Off",
            "tag": "Drafting",
            "sends": False,
            "summary": "Write, edit and approve drafts. Sending of any kind is switched off.",
            "effects": [
                "Drafts can still be written, edited and approved",
                "Simulate Send is switched off",
                "No delivery records are created",
                "Good while a batch is still being reviewed",
            ],
            "available": True,
            "reason": "",
        },
        {
            "id": "live",
            "label": "Live delivery",
            "short": "Live",
            "delivery": "SMTP",
            "tag": "Coming later",
            "sends": True,
            "summary": "Send approved drafts as real emails through your SMTP account.",
            "effects": [
                "Uses the SMTP details in the Delivery section",
                "Approval, do-not-contact and duplicate checks stay on",
                "Real emails leave your account",
            ],
            "available": LIVE_DELIVERY_AVAILABLE,
            "reason": "Not available yet. Live sending is switched on in a later version.",
        },
    ]


def _available_modes():
    return [m["id"] for m in get_modes() if m["available"]]


def init_settings(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS outreach_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)
    conn.commit()


def get_settings():
    settings = DEFAULTS.copy()

    with closing(connect()) as conn:
        init_settings(conn)

        rows = conn.execute(
            "SELECT key, value FROM outreach_settings"
        ).fetchall()

        for row in rows:
            if row["key"] in DEFAULTS:
                try:
                    settings[row["key"]] = json.loads(row["value"])
                except ValueError:
                    pass

    for key in LOCKED:
        settings[key] = True

    if settings["mode"] not in _available_modes():
        settings["mode"] = "test"

    settings["test_mode"] = settings["mode"] != "live"

    return settings


def clean_url(value):
    url = str(value or "").strip().rstrip("/")
    parts = urlparse(url)

    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("Ollama address must start with http:// or https://")

    return url


def _num(value, label, cast):
    try:
        return cast(value)
    except (ValueError, TypeError):
        raise ValueError(label + " must be a number")


def _line(value, label, max_len, required=False):
    text = " ".join(str(value or "").split())

    if required and not text:
        raise ValueError(label + " is required")

    if len(text) > max_len:
        raise ValueError(label + " is too long")

    return text


def _email(value, label):
    text = _line(value, label, 254)

    if text and not EMAIL_RE.match(text):
        raise ValueError(label + " is not a valid email address")

    return text


def build_settings(data):
    """Merge posted values over the saved ones and validate. Saves nothing."""
    settings = get_settings()

    for key in DEFAULTS:
        if key not in LOCKED and key not in DERIVED and key in data:
            settings[key] = data[key]

    mode = settings["mode"]

    if mode not in [m["id"] for m in get_modes()]:
        raise ValueError("Invalid delivery mode")

    if mode not in _available_modes():
        raise ValueError("Live delivery is not available yet")

    if settings["provider"] not in ("ollama", "disabled"):
        raise ValueError("Invalid AI provider")

    settings["ollama_url"] = clean_url(settings["ollama_url"])
    settings["model"] = _line(settings["model"], "Model", 120, required=True)
    settings["temperature"] = _num(settings["temperature"], "Temperature", float)
    settings["max_tokens"] = _num(settings["max_tokens"], "Maximum tokens", int)
    settings["timeout"] = _num(settings["timeout"], "Timeout", int)

    if not 0 <= settings["temperature"] <= 1:
        raise ValueError("Temperature must be between 0 and 1")

    if not 50 <= settings["max_tokens"] <= 2000:
        raise ValueError("Maximum tokens must be between 50 and 2000")

    if not 10 <= settings["timeout"] <= 300:
        raise ValueError("Timeout must be between 10 and 300 seconds")

    settings["company_name"] = _line(
        settings["company_name"], "Company name", 120, required=True
    )

    if settings["tone"] not in TONES:
        raise ValueError("Invalid tone")

    settings["email_max_words"] = _num(settings["email_max_words"], "Email length", int)
    settings["research_max_words"] = _num(settings["research_max_words"], "Research length", int)

    if not 30 <= settings["email_max_words"] <= 300:
        raise ValueError("Email length must be between 30 and 300 words")

    if not 30 <= settings["research_max_words"] <= 300:
        raise ValueError("Research length must be between 30 and 300 words")

    settings["extra_instructions"] = " ".join(
        str(settings["extra_instructions"] or "").split()
    )

    if len(settings["extra_instructions"]) > 600:
        raise ValueError("Extra instructions are limited to 600 characters")

    settings["smtp_host"] = _line(settings["smtp_host"], "SMTP host", 253)

    if " " in settings["smtp_host"]:
        raise ValueError("SMTP host cannot contain spaces")

    settings["smtp_port"] = _num(settings["smtp_port"], "SMTP port", int)

    if not 1 <= settings["smtp_port"] <= 65535:
        raise ValueError("SMTP port must be between 1 and 65535")

    settings["sender_name"] = _line(settings["sender_name"], "Sender name", 120)
    settings["sender_email"] = _email(settings["sender_email"], "Sender email")
    settings["reply_to"] = _email(settings["reply_to"], "Reply-to email")

    for key in LOCKED:
        settings[key] = True

    settings["test_mode"] = settings["mode"] != "live"

    return settings


def save_settings(data):
    settings = build_settings(data)

    with closing(connect()) as conn:
        init_settings(conn)

        for key, value in settings.items():
            conn.execute("""
                INSERT OR REPLACE INTO outreach_settings
                (key, value) VALUES (?, ?)
            """, (key, json.dumps(value)))

        conn.commit()

    return settings


def reset_settings():
    with closing(connect()) as conn:
        init_settings(conn)
        conn.execute("DELETE FROM outreach_settings")
        conn.commit()

    return get_settings()
