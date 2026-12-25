"""Remove secrets from text before it is stored, logged or returned.

Pattern matching cannot recognise every secret, so callers should still avoid passing secrets in.
Where a pattern is ambiguous it errs towards redacting too much.
"""

import re
from typing import Any

MASK = "[REDACTED]"
MAX_TEXT = 4_000

_SENSITIVE = (
    r"(?:password|passwd|passphrase|pwd|parola|secret|token|credentials?"
    r"|api[_-]?key|access[_-]?key|private[_-]?key|account[_-]?key|secret[_-]?key|encryption[_-]?key)"
)
_SENSITIVE_KEY = re.compile(rf"[\w.-]*{_SENSITIVE}", re.IGNORECASE)
_SENSITIVE_FLAG = re.compile(rf"--?[\w-]*{_SENSITIVE}", re.IGNORECASE)

# Values that point at a secret instead of containing one. Keeping them makes history useful.
_REFERENCE = re.compile(
    r"""(?:
        (?:var|local|data|module|each|random_password|aws_\w+|google_\w+|azurerm_\w+)\.[\w.\[\]*]+
      | \$\{[\w.]+\} | \$[A-Z_][A-Z0-9_]* | \$\{\{[^}]*\}\} | \{\{[^}]*\}\}
      | [\[{(] | \(sensitive | \(known | null | true | false | \[REDACTED\]?
    )""",
    re.VERBOSE,
)

_TOKENS = re.compile(
    r"""
      (?:-----BEGIN[ ][A-Z ]*PRIVATE[ ]KEY-----.*?(?:-----END[ ][A-Z ]*PRIVATE[ ]KEY-----|\Z))
    | \b(?:AKIA|ASIA)[A-Z0-9]{16}\b
    | \b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,})
    | \bglpat-[\w-]{16,}
    | \bsk-[\w-]{20,}
    | \bxox[a-z]-[\w-]{10,}
    | \bAIza[\w-]{30,}
    | \bhv[sb]\.[\w-]{20,}
    | \bgl(?:sa|c)_[\w=]{20,}
    | \beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*
    """,
    re.VERBOSE | re.DOTALL,
)
_AUTH_HEADER = re.compile(r"(authorization[\"']?[ \t]*[:=][ \t]*[\"']?[ \t]*\w+[ \t]+)[^\s\"']+", re.IGNORECASE)
_BEARER = re.compile(r"(\bbearer[ \t]+)[\w.~+/=-]{16,}", re.IGNORECASE)
_URL_PASSWORD = re.compile(r"(://[^:/\s@]*:)[^@\s/]+(?=@)")

_VALUE = r"""(?P<value>"(?:\\.|[^"\\])*"?|'(?:\\.|[^'\\])*'?|\{\{[^}]*\}\}|[^\s,;&"'}]+(?:\}(?=\s|$))?)"""
_ASSIGNMENT = re.compile(rf"(?P<key>{_SENSITIVE}[\"']?[ \t]*(?::=|=>|=|:)[ \t]*){_VALUE}", re.IGNORECASE)
_FLAG = re.compile(rf"(?P<key>(?<!\S)--?[\w-]*{_SENSITIVE}[ \t]+)(?!-){_VALUE}", re.IGNORECASE)
_PROSE = re.compile(
    r"(?P<key>\b(?:password|passphrase|parola)[ \t]+(?:is|este|e)[ \t]*:?[ \t]+)(?P<value>\S+)", re.IGNORECASE
)
_PROSE_TOKEN = re.compile(
    r"(?P<key>\b(?:token|secret|api key|cheia)[ \t]+(?:is|este|e)[ \t]*:?[ \t]+)(?P<value>(?=\S*\d)\S{6,})",
    re.IGNORECASE,
)


def _mask_value(match: re.Match[str]) -> str:
    value = match["value"]
    quote = value[0] if value[0] in "\"'" else ""
    inner = value.strip(quote) if quote else value
    if not inner or _REFERENCE.fullmatch(inner):
        return match[0]
    return f"{match['key']}{quote}{MASK}{quote}"


def redact(text: str) -> str:
    """Return text with recognised secrets replaced by a marker."""
    text = _TOKENS.sub(MASK, text)
    text = _AUTH_HEADER.sub(rf"\1{MASK}", text)
    text = _BEARER.sub(rf"\1{MASK}", text)
    text = _URL_PASSWORD.sub(rf"\1{MASK}", text)
    for pattern in (_ASSIGNMENT, _FLAG, _PROSE, _PROSE_TOKEN):
        text = pattern.sub(_mask_value, text)
    return text


def clean(text: str | None) -> str | None:
    """Prepare text for storage: without secrets, and of limited length."""
    if text is None:
        return None
    text = redact(text)
    return text if len(text) <= MAX_TEXT else f"{text[:MAX_TEXT]} [truncated]"


def is_sensitive_name(name: str) -> bool:
    """Whether a field with this name is expected to hold a secret."""
    return bool(_SENSITIVE_KEY.fullmatch(name))


def redact_value(value: Any) -> Any:
    """Redact every string inside nested dicts and lists, using key names as an extra signal."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        name = value.get("name") or value.get("Name")
        if isinstance(name, str) and _SENSITIVE_KEY.fullmatch(name):
            # {"name": "DB_PASSWORD", "value": "hunter2"}: how containers declare their environment.
            value = {k: MASK if k in ("value", "Value") and isinstance(v, str) else v for k, v in value.items()}
        return {
            key: MASK
            if isinstance(item, str) and _SENSITIVE_KEY.fullmatch(str(key)) and not _REFERENCE.fullmatch(item)
            else redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        items = [redact_value(item) for item in value]
        for index in range(1, len(items)):
            # ["--password", "hunter2"]: the secret is a separate argument.
            if isinstance(value[index - 1], str) and _SENSITIVE_FLAG.fullmatch(value[index - 1]):
                items[index] = MASK
        return items
    return value
