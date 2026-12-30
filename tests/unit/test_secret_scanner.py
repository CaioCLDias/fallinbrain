import pytest

from fallinbrain.services.secret_scanner import RegexSecretScanner, find_denylisted
from tests import fake_secrets

scanner = RegexSecretScanner()


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        (f"use {fake_secrets.GITHUB_TOKEN} for the API", "github_token"),
        (f"key {fake_secrets.AWS_ACCESS_KEY}", "aws_access_key"),
        (f"ANTHROPIC_API_KEY={fake_secrets.ANTHROPIC_KEY}", "anthropic_key"),
        (fake_secrets.PRIVATE_KEY_HEADER, "private_key"),
        (f"connect with {fake_secrets.URL_WITH_PASSWORD}", "url_with_password"),
        (fake_secrets.PASSWORD_ASSIGNMENT, "credential_assignment"),
        (f"value {fake_secrets.HIGH_ENTROPY}", "high_entropy_string"),
        (f"Authorization: Bearer {fake_secrets.JWT}", "jwt"),
    ],
)
def test_flags_secrets(text: str, rule: str) -> None:
    assert rule in {finding.rule for finding in scanner.scan(text)}


@pytest.mark.parametrize(
    "text",
    [
        "Decided to use Postgres full-text search before adding pgvector.",
        "Commit 3f786850e387550fdab836ed7e6dc881de23001b fixed the migration order.",
        "Request id 123e4567-e89b-12d3-a456-426614174000 reproduced the bug.",
        "Set password = <your-password> in the .env file.",
        "Use token: ${FALLINBRAIN_TOKEN} in the hook configuration.",
        "Connect to postgres://app:<password>@localhost:5432/app locally.",
        "The secret scanner rejects instead of masking.",
    ],
)
def test_ignores_ordinary_notes(text: str) -> None:
    assert list(scanner.scan(text)) == []


def test_finding_names_the_rule_not_the_value() -> None:
    findings = scanner.scan(fake_secrets.GITHUB_TOKEN)

    assert all(fake_secrets.GITHUB_TOKEN not in repr(finding) for finding in findings)


def test_denylist_matches_whole_words_ignoring_case() -> None:
    assert find_denylisted("Deployed the ACME billing service", ["acme"])
    assert not find_denylisted("Deployed the acmes service", ["acme"])
    assert not find_denylisted("anything", ["  "])


def test_redact_masks_values_and_keeps_context() -> None:
    scanner = RegexSecretScanner()
    text = f"{fake_secrets.PASSWORD_ASSIGNMENT} then {fake_secrets.URL_WITH_PASSWORD} ok"

    redacted, findings = scanner.redact(text)

    assert redacted == (
        "password = [REDACTED:credential_assignment] then "
        "postgres://app:[REDACTED:url_with_password]@db.internal:5432/app ok"
    )
    assert {finding.rule for finding in findings} == {"credential_assignment", "url_with_password"}
    assert scanner.redact("password = <your-password>") == ("password = <your-password>", [])
