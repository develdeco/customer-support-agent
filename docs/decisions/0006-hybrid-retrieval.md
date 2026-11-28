# 0006 Hybrid retrieval with reciprocal rank fusion, local embeddings

Status: accepted

## Context
Customers phrase questions loosely (semantic match needed) but also use exact terms like
"final sale" or order states (lexical match needed). The only required key is the Anthropic
one, so embeddings run locally.

## Decision
Articles are chunked by `##` section; each chunk is embedded with fastembed
`BAAI/bge-small-en-v1.5` (384 dimensions, ONNX on CPU) into a pgvector HNSW cosine index and
indexed for Postgres full-text search with weighted title, heading and body. A query runs both
searches, fuses the ranked lists with RRF (k=60), optionally reranks behind the `Reranker`
interface, and reports `relevant=false` when nothing plausibly matches so the agent can say it
does not know. Retrieval reaches the agent only through the `search_help_center` tool. Tuning
and measured numbers: retrieval ADRs 0020 and up.

## Consequences
No second API key; works offline after one model download. Postgres stays the only store.
