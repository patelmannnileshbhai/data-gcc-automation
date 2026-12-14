"""Flag conflicting GCC country references in job titles; not proof of residence."""
import re

ALIASES = {
    "Saudi Arabia": r"\b(?:kingdom of saudi arabia|saudi arabia|ksa)\b",
    "United Arab Emirates": r"\b(?:united arab emirates|uae|u\.a\.e\.?)\b",
    "Bahrain": r"\bbahrain\b",
    "Kuwait": r"\bkuwait\b",
    "Oman": r"\boman\b",
    "Qatar": r"\bqatar\b",
}

def country_conflict(rec):
    title = rec.get("designation") or ""
    hits = {country for country, pattern in ALIASES.items() if re.search(pattern, title, re.I)}
    expected = rec.get("country")
    if hits and expected not in hits:
        return "Country review required: title mentions " + ", ".join(sorted(hits)) + "; company country is " + str(expected)
    return None
