import re

_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\b(?:[a-z0-9]+[_-])*(?:password|passwd|pwd|secret|token|access[_-]?key|api[_-]?key|client[_-]?secret|authorization)\b\s*[:=]\s*)(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;]+)"
)
_AUTHORIZATION = re.compile(
    r"(?im)(\bauthorization\s*:\s*(?:bearer|token)\s+)[^\s,;]+"
)
_GITHUB_TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")
_AWS_ACCESS_KEY = re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")
_SLACK_TOKEN = re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
_URL_CREDENTIALS = re.compile(r"(?i)(https?://)[^/@\s]+:[^/@\s]+@")
_PRIVATE_KEY = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----.*?-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    re.DOTALL,
)


def redact_secrets(text: str) -> str:
    """Redact common credentials without writing the original text to logs."""
    redacted = _PRIVATE_KEY.sub("[REDACTED_PRIVATE_KEY]", text)
    redacted = _AUTHORIZATION.sub(r"\1[REDACTED]", redacted)
    redacted = _SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", redacted)
    redacted = _URL_CREDENTIALS.sub(r"\1[REDACTED]@", redacted)
    redacted = _GITHUB_TOKEN.sub("[REDACTED_GITHUB_TOKEN]", redacted)
    redacted = _AWS_ACCESS_KEY.sub("[REDACTED_AWS_KEY]", redacted)
    redacted = _SLACK_TOKEN.sub("[REDACTED_SLACK_TOKEN]", redacted)
    return _JWT.sub("[REDACTED_JWT]", redacted)
