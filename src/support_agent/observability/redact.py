"""PII redaction for traces and logs.

Redacts emails, US street addresses (pattern based plus the fixture addresses), payment card
numbers, last-4 fragments, CVV/security codes and US phone numbers. Order numbers (QM-100001),
article ids (KB-012), SKUs, money amounts and dates are left intact.

`redact` is idempotent: placeholders never match any rule.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

EMAIL = "[EMAIL]"
ADDRESS = "[ADDRESS]"
CARD = "[CARD]"
CARD_LAST4 = "[CARD_LAST4]"
CVV = "[CVV]"
PHONE = "[PHONE]"

# Also matches the percent-encoded form (name%40example.com) that shows up in logged URLs.
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+(?:@|%40)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")

# 13-19 digits, optionally separated by single spaces or dashes; not part of a longer token.
_CARD_RE = re.compile(r"(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])")

_LAST4_RES = (
    re.compile(r"\b(?:card\s+)?ending\s+(?:in\s+|with\s+)?\d{4}(?!\d)", re.IGNORECASE),
    re.compile(
        r"\blast\s+(?:4|four)(?:\s+digits)?(?:\s+(?:of\s+(?:the|my)\s+card|are|is))?\s*:?\s*\d{4}(?!\d)",
        re.IGNORECASE,
    ),
)

_CVV_RE = re.compile(
    r"\b(?:cvv2?|cvc2?|csc|cid|security\s+code|card\s+verification(?:\s+(?:code|value|number))?)"
    r"(?:\s+(?:is|was|of))?\s*[:#=-]?\s*\d{3,4}(?!\d)",
    re.IGNORECASE,
)

_PHONE_RE = re.compile(
    r"(?<![\w-])(?:\+?1[\s.-]?)?"
    r"(?:\(\d{3}\)\s?\d{3}[\s.-]?\d{4}|\d{3}[\s.-]\d{3}[\s.-]\d{4}|[2-9]\d{2}[2-9]\d{6})"
    r"(?![\w-])"
)

_SUFFIXES = (
    "Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Way|Terrace|Ter|"
    "Place|Pl|Circle|Cir|Highway|Hwy|Parkway|Pkwy|Trail|Square|Sq"
)
_ADDRESS_RE = re.compile(
    r"\b\d{1,6}(?:\s+(?:N|S|E|W|NE|NW|SE|SW)\.?)?\s+"
    r"(?:[A-Z][A-Za-z0-9.'-]*\s+){0,3}?[A-Z][A-Za-z0-9.'-]*\s+"
    rf"(?i:{_SUFFIXES})\b\.?"
    r"(?:,?\s+(?i:Apt|Apartment|Unit|Suite|Ste)\.?\s+#?\w+|,?\s+#\w+)?"
    r"(?:,\s*[A-Z][A-Za-z .'-]+,?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?)?"
)
_PO_BOX_RE = re.compile(r"\bP\.?\s?O\.?\s+Box\s+\d+\b", re.IGNORECASE)


def _fixture_address_re() -> re.Pattern[str] | None:
    """Literal fixture street lines (case-insensitive), so odd suffixes like 'Ridge' are covered."""
    try:
        from support_agent.seed.fixtures import FIXTURES
    except Exception:  # pragma: no cover - fixtures are optional for redaction
        return None
    lines = sorted({c.address.line1 for c in FIXTURES}, key=len, reverse=True)
    if not lines:
        return None
    return re.compile(r"\b(?:" + "|".join(re.escape(x) for x in lines) + r")\b", re.IGNORECASE)


_FIXTURE_ADDRESS_RE = _fixture_address_re()


def redact(text: str) -> str:
    """Return `text` with PII replaced by placeholders."""
    if not text:
        return text
    out = _EMAIL_RE.sub(EMAIL, text)
    out = _CVV_RE.sub(CVV, out)
    for rx in _LAST4_RES:
        out = rx.sub(CARD_LAST4, out)
    out = _CARD_RE.sub(CARD, out)
    if _FIXTURE_ADDRESS_RE is not None:
        out = _FIXTURE_ADDRESS_RE.sub(ADDRESS, out)
    out = _ADDRESS_RE.sub(ADDRESS, out)
    out = _PO_BOX_RE.sub(ADDRESS, out)
    return _PHONE_RE.sub(PHONE, out)


def redact_obj(obj: Any) -> Any:
    """Recursively redact every string in a JSON-like structure (dict keys are kept)."""
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, Mapping):
        return {k: redact_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [redact_obj(v) for v in obj]
    if isinstance(obj, BaseModel):
        return redact_obj(obj.model_dump(mode="json"))
    return obj
