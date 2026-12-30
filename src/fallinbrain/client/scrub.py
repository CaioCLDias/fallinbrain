"""Local scrub: mask secrets before text leaves the machine for a distiller, and drop any
distilled candidate that still trips a rule. The server gate checks again and rejects."""

import re
from collections.abc import Sequence

from fallinbrain.client.candidates import Candidate
from fallinbrain.services.secret_scanner import RegexSecretScanner, find_denylisted

_scanner = RegexSecretScanner()


def mask(text: str, denylist: Sequence[str]) -> tuple[str, list[str]]:
    """Redact secrets and denylisted terms. Returns the text and the rule names that hit."""
    masked, findings = _scanner.redact(text)
    rules = [finding.rule for finding in findings]
    for term in (term for term in denylist if term.strip()):
        pattern = re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)
        masked, count = pattern.subn("[REDACTED:denylist]", masked)
        if count and "denylist" not in rules:
            rules.append("denylist")
    return masked, rules


def is_clean(candidate: Candidate, denylist: Sequence[str]) -> bool:
    text = candidate.text()
    return (
        not _scanner.scan(text) and not find_denylisted(text, denylist) and "[REDACTED:" not in text
    )
