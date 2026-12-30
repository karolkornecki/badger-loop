"""Remove credentials from controller-published text and structured material."""

import json
import re
from collections.abc import Sequence

MARKER = b"[REDACTED]"
_TOKEN = re.compile(
    rb"\b(?:sk-[a-zA-Z0-9_-]{20,}|gh[pousr]_[a-zA-Z0-9]{20,}|AKIA[A-Z0-9]{16})\b"
)
_PRIVATE_KEY = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
    re.DOTALL,
)
_ASSIGNMENT = re.compile(
    rb"""(?ix)(\b[a-z0-9_]*(?:api_?key|token|password|secret)["']?\s*[:=]\s*(?P<quote>["']))[^"'\r\n]+(?P=quote)"""
)
_BARE = re.compile(
    rb"(?im)(^[\t ]*(?:export[\t ]+)?[a-z0-9_]*(?:api_?key|token|password|secret)[\t ]*=[\t ]*)[a-z0-9_./+\-]{8,}(?=[\t ]*$)"
)


def _credential_fields(document):
    if isinstance(document, dict):
        for key, value in document.items():
            name = key.lower().replace("_", "").replace("-", "")
            if isinstance(value, str) and name in {
                "key",
                "apikey",
                "token",
                "accesstoken",
                "refreshtoken",
                "access",
                "refresh",
                "password",
                "secret",
            }:
                yield value
            elif isinstance(value, (dict, list)):
                yield from _credential_fields(value)
    elif isinstance(document, list):
        for value in document:
            yield from _credential_fields(value)


def _variants(values: Sequence[str]) -> tuple[bytes, ...]:
    variants = set()
    credentials = list(values)
    for value in values:
        try:
            document = json.loads(value)
        except (ValueError, TypeError):
            continue
        credentials.extend(_credential_fields(document))
    for value in credentials:
        if value:
            variants.add(value.encode("utf-8"))
            for ascii_only in (True, False):
                variants.add(
                    json.dumps(value, ensure_ascii=ascii_only)[1:-1].encode("utf-8")
                )
    return tuple(sorted(variants, key=lambda value: (-len(value), value)))


def redact_bytes(data: bytes, values: Sequence[str] = ()) -> bytes:
    """Preserve ordinary log bytes while replacing known or recognizable credentials."""
    for secret in _variants(values):
        data = data.replace(secret, MARKER)
    data = _TOKEN.sub(MARKER, data)
    data = _PRIVATE_KEY.sub(MARKER, data)
    data = _ASSIGNMENT.sub(lambda match: match[1] + MARKER + match["quote"], data)
    return _BARE.sub(lambda match: match[1] + MARKER, data)


def redact_text(data: str, values: Sequence[str] = ()) -> str:
    return redact_bytes(data.encode("utf-8"), values).decode("utf-8")


def redact_data(value, values: Sequence[str] = ()):
    """Redact strings before JSON encoding so escaped credentials cannot leak."""
    if isinstance(value, str):
        return redact_text(value, values)
    if isinstance(value, list):
        return [redact_data(item, values) for item in value]
    if isinstance(value, dict):
        return {
            redact_text(key, values) if isinstance(key, str) else key: redact_data(
                item, values
            )
            for key, item in value.items()
        }
    return value


def require_public_input(value: str, secrets: Sequence[str]) -> None:
    """Reject sensitive immutable inputs before recording their original digests."""
    if redact_text(value, secrets) != value:
        raise ValueError("configuration or task contains sensitive material")
