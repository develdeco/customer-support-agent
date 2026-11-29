# 0021 Relevance gate calibrated on real scores

Status: accepted

## Context
`SearchResponse.relevant` tells the agent to say "I could not find that" and offer a human. The
skeleton gate (cosine >= 0.35 or any full-text match) reported every query relevant: no-answer
accuracy 0.000 on the 10 unanswerable queries, so the agent would always answer from the
nearest article. Cosine similarity with bge-small is 0.46-0.72 for off-topic queries, so a low
fixed threshold can never fire.

## Decision
`relevant` is true when the best returned chunk clears a threshold, picked per signal by
sweeping every observed value (bench `--experiments`) and taking the highest no-answer accuracy
that keeps at least 97 percent of answerable queries relevant:

| Signal | Threshold | no-answer accuracy | answerable kept relevant |
|---|---|---|---|
| best cosine similarity (no reranker, merge 300) | 0.65 | 0.90 | 0.986 (shipped run: 0.972) |
| best reranker logit (shipped) | -8.6 | 0.90 | 0.972 |

The reranker threshold sits in the gap between the worst unanswerable query that must be caught
(-8.83, "buy now pay later") and the best answerable one that is lost (-8.37). Lost answerable
queries are "get me a real person" (-11.2) and "the vase I got was smashed" (-10.6): short,
conversational, and handled by the router intent and escalation path rather than by search.
Combining similarity with the logit did not help on this set, so the gate stays one signal.
`HashEmbedder` (tests only) has a different cosine scale, so `build_params` gives it a permissive
0.1 gate; the real-model thresholds live in `RetrievalParams` and must be re-run on a model change.

## Consequences
Unanswerable queries now reach the agent as `relevant=false` 9 times in 10. One unanswerable
query still passes ("pick up my order at a store", logit -7.5, on topic words) and about 3 percent
of answerable ones are wrongly gated; both rates come from 10 and 72 queries, so treat them as
estimates. The agent must still judge whether returned chunks answer the question.
