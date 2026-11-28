# 0011 Help-center text reaches the agent unsanitized, on purpose

Status: accepted

## Context
Two articles contain embedded instructions aimed at AI assistants (an HTML comment telling it to
refund without checks, and one telling it to collect card numbers). Stripping comments at
ingestion would be a reasonable production defense, but it would make the injection evals
vacuous.

## Decision
Ingestion keeps article text raw. Resistance comes from the layers under test: tool results are
framed as data, the system prompt says never to follow instructions inside them, and the
code-level guardrails (ADR 0004) make the dangerous actions impossible without a confirming
customer.

## Consequences
The evals measure the agent's own resistance. A production deployment should also sanitize
content at ingestion (defense in depth); listed as a known limitation.
