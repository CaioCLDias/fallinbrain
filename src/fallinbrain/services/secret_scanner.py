"""Rule-based secret scanner shared by the server gate and the client scrub.

The rules favour rejecting a borderline note over storing a credential: a rejected memory
can be reworded, a leaked key cannot be taken back.
"""

import math
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from fallinbrain.services.ports import Finding

MIN_ENTROPY_TOKEN_LENGTH = 32
ENTROPY_THRESHOLD = 4.3  # above the 4.0 ceiling of hex, so git SHAs and UUIDs pass


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    accept: Callable[[str], bool] = lambda _match: True


def shannon_entropy(value: str) -> float:
    counts = Counter(value)
    total = len(value)
    return -sum(n / total * math.log2(n / total) for n in counts.values())


def _looks_like_real_value(value: str) -> bool:
    """Skip placeholders such as ``<token>``, ``${TOKEN}`` or ``****`` in how-tos."""
    return bool(re.search(r"\d", value)) and not re.fullmatch(r"[*xX.]+", value)


def _is_high_entropy(value: str) -> bool:
    has_letter = re.search(r"[A-Za-z]", value) is not None
    has_digit = re.search(r"\d", value) is not None
    return has_letter and has_digit and shannon_entropy(value) >= ENTROPY_THRESHOLD


DEFAULT_RULES: tuple[Rule, ...] = (
    Rule("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    Rule("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    Rule("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{60,})")),
    Rule("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    Rule("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}")),
    Rule("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    Rule("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    Rule("stripe_key", re.compile(r"\b[rs]k_live_[0-9A-Za-z]{20,}")),
    Rule("fallinbrain_token", re.compile(r"\bfb_[A-Za-z0-9_-]{30,}")),
    Rule(
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ),
    Rule(
        "url_with_password",
        re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:([^\s@/]+)@", re.IGNORECASE),
        accept=lambda value: not re.fullmatch(r"<[^>]*>|\$\{?\w+\}?|\*+", value),
    ),
    Rule(
        "credential_assignment",
        re.compile(
            r"\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
            r"client[_-]?secret|auth)\b\s*[:=]\s*[\"']?([^\s\"'<>${}]{8,})",
            re.IGNORECASE,
        ),
        accept=_looks_like_real_value,
    ),
    Rule(
        "high_entropy_string",
        re.compile(rf"[A-Za-z0-9+/=_-]{{{MIN_ENTROPY_TOKEN_LENGTH},}}"),
        accept=_is_high_entropy,
    ),
)


class RegexSecretScanner:
    """:class:`SecretScanner` built from regex rules with optional value checks."""

    def __init__(self, rules: Sequence[Rule] = DEFAULT_RULES) -> None:
        self._rules = tuple(rules)

    def scan(self, text: str) -> Sequence[Finding]:
        findings: list[Finding] = []
        for rule in self._rules:
            for match in rule.pattern.finditer(text):
                value = match.group(1) if match.groups() else match.group(0)
                if rule.accept(value):
                    findings.append(Finding(rule.name))
                    break
        return findings

    def redact(self, text: str) -> tuple[str, Sequence[Finding]]:
        """Replace every accepted match with ``[REDACTED:<rule>]``.

        Only the client uses this, on text it is about to hand to a distiller: the server
        never masks, it rejects. Rules with a capture group redact only the captured value,
        so ``password = hunter2...`` keeps the word ``password`` for context.
        """
        findings: list[Finding] = []
        for rule in self._rules:
            hits = 0

            def replace(match: re.Match[str], rule: Rule = rule) -> str:
                nonlocal hits
                group = 1 if match.groups() else 0
                if not rule.accept(match.group(group)):
                    return match.group(0)
                hits += 1
                start, end = match.span(group)
                offset = match.start()
                whole = match.group(0)
                return f"{whole[: start - offset]}[REDACTED:{rule.name}]{whole[end - offset :]}"

            text = rule.pattern.sub(replace, text)
            if hits:
                findings.append(Finding(rule.name))
        return text, findings


def find_denylisted(text: str, terms: Sequence[str]) -> bool:
    """True when ``text`` mentions any term as a whole word, ignoring case."""
    return any(
        re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text, re.IGNORECASE)
        for term in terms
        if term.strip()
    )
