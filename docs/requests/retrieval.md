# Requests from the retrieval track

No contract, dependency or wiring change is needed: the reranker and the gate are activated
through the existing `Settings.reranker` field and `retrieval/factory.py`. One recommendation:

## 1. Default `reranker` to "fastembed" in production configuration

Why: measured on 82 labeled queries (ADR 0020), the reranker lifts recall@5 from 0.972 to 1.000
and MRR from 0.860 to 0.867 for about +170 ms per search (p50 about 190-220 ms). Worth it for a
support agent where a missed article means a wrong or empty answer; not worth it for offline
tests.

Proposed diff (`src/support_agent/config.py`):

```diff
-    reranker: Literal["none", "fastembed"] = "none"
+    reranker: Literal["none", "fastembed"] = "fastembed"
```

If applied, the offline test settings must opt out or tests would download the model. Proposed
diff (`tests/conftest.py`, `settings` fixture):

```diff
         embedder="hash",
+        reranker="none",
```

Alternative with no shared-file change: leave the default "none" and set `RERANKER=fastembed` in
`.env.example` and `compose.yaml` (the retrieval gate calibration covers both paths).

## 2. Model prefetch (Dockerfile / README, optional)

The reranker model (`Xenova/ms-marco-MiniLM-L-6-v2`, about 80 MB) downloads on first use into
`Settings.fastembed_cache_dir`, like the embedding model. For a container that must start offline,
run the benchmark or `FastEmbedReranker()` once at image build with `FASTEMBED_CACHE_PATH` set.

## 3. Note for the agent/tool owners (no change requested)

- Chunks are fewer and larger now (148 instead of 310; merged sections carry inline `## heading`
  lines). Citations still use `chunk.article_id`, `title`, `slug`.
- `SearchResponse.relevant` is now meaningful (9 of 10 unanswerable queries report false).
- Retrieval may still return outdated articles (KB-005, KB-011, KB-015, KB-037); each chunk
  carries `updated_at` so the resolver can prefer the newest, per `docs/domain.md`.
- `HybridRetriever(sessions, embedder, reranker, params=RetrievalParams(...))` replaced the
  `candidates=` and `min_similarity=` keyword arguments. `NoopReranker` was removed.
