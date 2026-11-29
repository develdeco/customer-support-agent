# 0070 Two-layer redaction before export

## Status
accepted

## Context
Traces and logs must never carry customer emails, addresses or payment fragments. The Langfuse
SDK offers a `mask` hook (input, output, metadata) and `mask_otel_spans` (all string attributes),
but span events and names are not maskable.

## Decision
One regex module (`redact.py`) is the single source of truth. It is applied through `mask` for
structured data and `mask_otel_spans` as a net over every string attribute; the net fails closed
(drops attributes if redaction raises). Errors are reported as an exception type name so no user
text enters span events. Span names are redacted at creation. The same `redact` backs a logging
filter on root and uvicorn handlers.

## Consequences
- Regexes are heuristic: a name in free text is not redacted, and rare false positives (a long
  digit run) are accepted over leaks.
- The redaction tests are the contract; new PII classes are added there first.
- Redaction cost is paid on the export thread for attributes and inline for mask; it is small.
