# 0020 Retrieval tuning, measured on 82 labeled queries

Status: accepted

## Context
ADR 0006 chose hybrid retrieval but left tuning open. `evals/datasets/v1/retrieval_queries.yaml`
holds 82 customer-style queries (72 answerable, 10 unanswerable), labeled by reading the
articles, never from retriever output; outdated articles are never relevant. The benchmark
(`uv run python -m support_agent.retrieval.bench [--experiments]`) uses real
`BAAI/bge-small-en-v1.5` embeddings and pgvector; k=5 distinct articles; latency is p50 / p95 ms
per search on a laptop CPU.

## Decision
Ship: reranker `Xenova/ms-marco-MiniLM-L-6-v2` over 10 fused candidates, at most 2 chunks per
article, sections under 300 characters merged into the next (310 -> 148 chunks), RRF k 60,
full-text AND semantics. Rows are single changes against the baseline.

| Variant | recall@5 | MRR | p50 / p95 ms |
|---|---|---|---|
| baseline (hybrid RRF, 20 candidates, 310 chunks) | 0.931 | 0.843 | 15 / 17 |
| FTS any-word (OR) | 0.889 | 0.801 | 16 / 17 |
| max 1 chunk per article | 0.958 | 0.849 | 14 / 16 |
| merge sections < 300 / 500 / 800 chars | 0.944 / 0.944 / 0.972 | 0.853 / 0.811 / 0.830 | 14 |
| reranker, 20 / 10 / 40 candidates | 0.958 / 0.972 / 0.944 | 0.840 / 0.848 / 0.834 | 228 / 147 / 456 |
| **shipped: reranker c10 + max 2 + merge 300** | **1.000** | **0.867** | 219 / 299 |
| reranker c10 + max 2 + merge 800 | 1.000 | 0.885 | 371 / 428 |
| no reranker, max 2 + merge 300 | 0.972 | 0.860 | 14 / 16 |

Rejected: OR full-text (noisy matches outrank good ones), RRF k 10 and 30 (recall 0.917), plain
candidates 10 and 40 (no recall change), reranker with 40 candidates (more noise, 3x latency), merge 500 and 800 (MRR gain of 0.018 does not pay for
+150 ms; larger chunks also dilute citations). Max 2 per article is kept for context diversity
(max 2 leaves recall@5 unchanged; max 1 would stop the agent reading two sections of one article).

## Consequences
The reranker lifts recall@5 from 0.972 to 1.000 and MRR by 0.007 (about 2 of 72 queries) for
about +170 ms per search; on a 40-article corpus that is a modest gain, so the setting stays an
option (`RERANKER=fastembed`), recommended on, and the pipeline is already good without it. The
labeled set is small: differences under 0.02 are within one query and should not be over-read.
Retrieval can still return outdated articles (KB-005); preferring the newest `updated_at` is
the agent's job, per the domain spec.
