"""Shared designation filter for discovery and database batches."""
import re
PATTERNS = {
    "executive": r"\b(?:ceo|chief executive officer|co[ -]?founder|founder|managing director)\b",
    "technology": r"\b(?:cto|cio|chief technology officer|chief information officer|head of (?:it|technology)|it manager)\b",
    "hr": r"\b(?:hr|human resources|people operations)\b",
    "sales": r"\b(?:sales|business development|commercial)\b",
    "operations": r"\b(?:coo|chief operating officer|operations|general manager)\b",
    "finance": r"\b(?:cfo|chief financial officer|finance|financial controller)\b",
}
def matches(title, role="all"):
    return role == "all" or bool(role in PATTERNS and re.search(PATTERNS[role], title or "", re.I))
