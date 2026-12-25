"""Secrets must never survive redaction; ordinary infrastructure text must."""

import pytest

from platform_agent.security.redaction import redact, redact_value

pytestmark = pytest.mark.security

# Built from pieces so that secret scanners do not flag this repository.
AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
GITHUB = "ghp_" + "a1B2" * 9
JWT = "eyJhbGciOiJIUzI1NiJ9" + "." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0" + "." + "dBjftJeZ4CVPmB92K27uhbUJU1p1r"
PEM_HEAD = "-----BEGIN RSA " + "PRIVATE KEY-----"
PEM_TAIL = "-----END RSA " + "PRIVATE KEY-----"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (f"aws configure set aws_access_key_id {AWS_KEY}", AWS_KEY),
        ('aws_secret_access_key = "wJalrXUtnFEMI/K7MDENG+bPxRfiCY"', "wJalrXUtnFEMI/K7MDENG+bPxRfiCY"),
        (f"git clone https://x-access-token:{GITHUB}@github.com/o/r", GITHUB),
        ("glpat-" + "x9Y8z7W6v5U4t3S2r1Q0", "x9Y8z7W6v5U4t3S2r1Q0"),
        ("sk-ant-" + "api03-abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnopqrstuvwxyz"),
        ("xoxb-" + "123456789012-abcdefghijkl", "abcdefghijkl"),
        ("hvs." + "CAESIabcdefghijklmnopqrstuvwx", "CAESIabcdefghijklmnopqrstuvwx"),
        (f"Authorization: Bearer {JWT}", JWT),
        ("Authorization: Splunk 0a1b2c3d-1111-2222-3333-444455556666", "0a1b2c3d-1111"),
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"),
        ("postgres://app:s3cr3tpw@db.internal:5432/shop", "s3cr3tpw"),
        ("redis://:s3cr3tpw@cache:6379", "s3cr3tpw"),
        ("mysql -u root --password hunter2xyz", "hunter2xyz"),
        ("DB_PASSWORD=hunter2xyz", "hunter2xyz"),
        ('{"client_secret": "hunter2xyz"}', "hunter2xyz"),
        ("password: 'two words here'", "two words here"),
        ('password = "with \\" escaped quote"', "escaped quote"),
        ("the password is hunter2xyz", "hunter2xyz"),
        ("parola este hunter2xyz", "hunter2xyz"),
        (f"{PEM_HEAD}\nMIIEabc\ndef\n{PEM_TAIL}", "MIIEabc"),
        (f"{PEM_HEAD}\nMIIEabc truncated output", "MIIEabc"),
        ("SPLUNK_TOKEN: 0a1b2c3d-1111-2222-3333-444455556666", "0a1b2c3d-1111"),
        ("AccountKey=abcd1234abcd1234==;EndpointSuffix=core.windows.net", "abcd1234abcd1234"),
    ],
)
def test_secret_is_removed(text: str, secret: str) -> None:
    result = redact(text)
    assert secret not in result
    assert "[REDACTED" in result


@pytest.mark.parametrize(
    "text",
    [
        "password = var.db_password",
        "password = random_password.db.result",
        "password: ${DB_PASSWORD}",
        "password: {{ vault_db_password }}",
        "secret_arn = aws_secretsmanager_secret.db.arn",
        "Rotate the token every 90 days",
        "Plan: 12 to add, 0 to change, 0 to destroy.",
        "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        "arn:aws:iam::123456789012:role/deploy",
        "https://github.com/org/repo.git",
        "tokens per second = 40",
        '{"secret": {"name": "db"}}',
        "password = (sensitive value)",
        "max_tokens = 4096",
    ],
)
def test_ordinary_text_is_unchanged(text: str) -> None:
    assert redact(text) == text


def test_redaction_is_idempotent() -> None:
    once = redact("DB_PASSWORD=hunter2xyz and postgres://a:b0bpass@h/db")
    assert redact(once) == once


def test_nested_values_are_redacted_including_by_key_name() -> None:
    value = {"db": {"password": "plain", "port": 5432}, "args": ["--token", "TOKEN=abcdef123"]}
    result = redact_value(value)
    assert result["db"] == {"password": "[REDACTED]", "port": 5432}
    assert "abcdef123" not in str(result)
